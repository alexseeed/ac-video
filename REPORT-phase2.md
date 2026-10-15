# REPORT Phase 2 · ac-video

Stand: 15.10.2026. Umsetzung nach Ponytail (full), beide Specs und betroffener Phase-1-Code einschließlich Aufrufern, Fixtures, Konfiguration und Tests gelesen. Branch `phase2` beibehalten; kein Commit, Push, Branchwechsel oder Deployment. Alle Laufzeitdaten, Medien, Datenbanken, temporären Dateien und Logs liegen unter `/Volumes/Untitled/Codex/pitchlane-clone-20261015/data`.

## Änderungen

- **Worker:** Uploadslots begrenzen nur Direct-Upload-Anlage und Datei-PUT. Wiederaufnahme und Mux-Verarbeitung bis `ready` halten keinen Slot. `run()` verwaltet höchstens `WORKER_BATCH_SIZE` aktive Jobs und claimt freie Kapazität fortlaufend nach; `once()` verarbeitet weiterhin genau einen Claim. Persistenter Mux-Ledger, Lease-Token, Fehlerisolation und Begrenzung der Encoder bleiben erhalten.
- **Screenshots/Renderer:** Lazy Loading wird durch 800-px-Scrollschritte bis maximal 8000 px aktiviert; anschließend zurück nach oben und kurze Netzwerkruhe innerhalb derselben 20-s-Deadline. Obere fixe/sticky Header werden separat aufgenommen, im scrollenden Hintergrund ausgeblendet und beim Rendern oben eingesetzt. Optionale `scroll`-Bewegungen `[start, end, deltaPx]` verwenden seitenrelative Sekunden und Smoothstep-Easing; `[]` hält eine Seite statisch, ohne Feld bleibt das Phase-1-Verhalten. Die Bubble erhält eine 2-px-Alpha-Kante und den kalibrierten optionalen Schatten.
- **Native Webhooks:** Nur `video`, `eventAt`, `event`, `viewerUrl`, bei Zuschauerereignissen zusätzlich `viewedAt` auf Top-Level. Keine Leadfelder oder erfundenen IDs/Aliase außerhalb der nativen Dokumentstruktur. `video` enthält `_id`, native Status-/Import-/Zeit-/Storagefelder und Leadwerte in `originalRow`, `_backupVariables` sowie den ausdrücklich geforderten `variables`. Die sechs dokumentierten Medienfelder werden ausschließlich bei `VIDEO_RENDERED` ergänzt. Tests vergleichen alle vier nativen Fixtures mit einer ausdrücklichen Liste erlaubter Unterschiede; alle zehn Trigger werden geprüft.
- **Speicher:** Outbox referenziert die einzige Payload in `events`; transaktionale Migration der Phase-1-Tabellen einschließlich Wiederherstellung leerer Event-Payloads aus alten Outbox-Kopien und Rollback bei fehlenden offenen Payloads. Beim Serverstart und danach täglich werden terminale Outbox-Zeilen und nicht mehr referenzierte Payloads über 90 Tage entfernt. Eventzeilen bleiben für FIRST/Dedupe erhalten. Offene Zustellungen behalten ihre Payload bis zum terminalen Zustand; SQLite kann freigegebene Seiten wiederverwenden. Historische Zustellungen behalten ihre bereits gespeicherten Payloadbytes.
- **Landingpage:** Dunkler Hintergrund, Vorlagenfarben, Player links, Titel/Creator darunter, CTA und Calendly daneben bzw. mobil darunter. Escaping, Fokusmarkierung, iframe-Titel, CSP, Domainbindung, noindex, signierte Beacons und interner Modus bleiben erhalten. Kalenderlink öffnet ein separates Fenster mit `noopener noreferrer`.
- **Deploy-Vorbereitung:** Node-22-slim-Dockerfile mit kompiliertem Servergraph, SQLite und Nicht-root-Benutzer; kein Playwright/ffmpeg im Laufzeitimage. Compose mit Traefik/TLS, `${PUBLIC_HOST}`, `.env` und Bind-Mount `/opt/ac-video/data`; ausschließlich `.env.example` mit Platzhaltern. `DATA_ROOT_DIR` ermöglicht den späteren Container-Mount mit unveränderten Pfad-/Symlinkgrenzen. `/healthz` prüft SQLite. [DEPLOYMENT.md](DEPLOYMENT.md) beschreibt DNS, Erststart, Online-Backup, Wiederherstellung und Rollback.
- **Betriebsskripte:** LaunchAgent und Startskript mit `caffeinate -i`, Eigentümer-/600-Prüfung der späteren Worker-Env, Absturzneustart und Logs im Datenroot. `e2e-local.sh` erstellt eine frische lokale, webhookfreie Testinstanz und eine Kampagnenkopie mit lokaler Domain; der tatsächliche spätere Lauf benötigt Mux-Zugangsdaten ausschließlich aus der Umgebung. Unbekannte Argumente werden verworfen. `migrate-webhooks.ts` verwendet nur einen lokalen JSON-Export und die eigene Server-API; Dry-Run ist Standard, Apply idempotent und Ausgabe maskiert.

## Prüfungen

Die letzte Gesamtsuite auf dem endgültigen Code einschließlich Screenshot-Pixelprüfungen bestand **40/40 Tests in 26,683 s**, ohne Fehler oder übersprungene Tests. Zuvor bestand der gezielte Render-Testlauf **3/3 Tests**. Die endgültigen Abschlusslogs stehen unter `data/phase2-test-output.txt`, `data/phase2-render-tests-final.txt`, `data/phase2-compat-output.txt` und `data/phase2-check-output.txt`.

| Abschlussprüfung | Ergebnis |
| --- | --- |
| `npm test` | PASS · 40/40 · 26,683 s |
| `npm run compat` | PASS · vier erzeugte Trigger, vier native Captures und A2-Sample |
| `npm run check` | PASS · TypeScript ohne Fehler |
| Zwei Pilot-Vergleichsrender | PASS · 1080p24, 2661 Frames, Audio/IDR/Kontinuität geprüft |
| Sechs Vergleichsbilder | Erstellt und visuell geprüft; sichtbare Abweichungen unten quantifiziert |
| Desktop-/Mobil-Screenshots | PASS · Pilot mit korrigiertem eigenem Poster, lokale Player-/Kalender-Fakes |
| `git diff --check` | PASS |

Der erste parallele Gesamtlauf bestand **37/40 Tests**. Unter gleichzeitiger Test-, Browser- und Renderlast scheiterten drei Zeitprüfungen (Navigation innerhalb kurzer Testdeadline, 20-s-Vollseitenaufnahme, Durchsatz-Wallzeit). Die Strukturprüfungen für Slotfreigabe und fortlaufendes Claiming bestanden. `npm test` führt die Dateien jetzt nacheinander aus, damit mehrere Chromium-/Encoderprüfungen den Air nicht gegenseitig belasten; die eigentlichen Zeitgrenzen wurden nicht erhöht. Der ursprüngliche Log bleibt unter `data/phase2-test-parallel-first.txt` erhalten.

Der letzte Worker-Nachweis erreichte **6 Jobs mit je 2 s Fake-Mux-Verarbeitung in 4,667 s** (sequentielle Verarbeitung mindestens 12 s), maximal 2/2 Uploadslots, keine Slots beim Asset-Polling, neue Claims vor Abschluss des vorherigen Batches. Messdatei: `data/tests/worker-throughput-cAWmX5/throughput.json`.

Zusätzlich ausgeführt: Shellsyntax, `plutil` der LaunchAgent-Datei und kompilierter Server-/SQLite-Healthcheck unter `data/server-smoke/`. Kein Docker-Befehl wurde ausgeführt; Docker ist auf diesem Arbeitsrechner nicht verfügbar. Der E2E-Test führt das wirkliche Shellskript mit synthetischem Video, lokaler Website und lokalen Fake-Mux-Zugangsdaten aus.

Die synthetische Phase-1-Renderregression erzeugte weiterhin ein valides 12-s-Video in 1080p30 mit durchgehendem AAC-Ton und drei Segmenten. Gemessene Renderzeit: **13,576 s** inklusive Aufnahme/Cacheaufbau unter laufender Fremdlast. Ausgabe und drei Kontrollbilder: `data/render-tests/render-acceptance-1792065541461/`; Log: `data/phase2-render-acceptance.log`. Kein Dauerdurchsatz wird daraus abgeleitet.

## Pilot und Kalibrierung

Die validierte Vorlage und ihre Assets liegen unter `data/campaigns/tciwZz9Kl8bSS12tOOFkg/`. Originalmaterial bleibt erhalten. Seite 3 wurde aus dem öffentlich sichtbaren Google Doc ohne Login aufgenommen; Seite 4 aus der freigegebenen eigenen Bewertungsseite. Beide sind statische 1920×1080-Bilder.

Die Referenz-Bubble misst **300 px** bei **60 px Abstand rechts/unten** auf 1920×1080; linke obere Ecke `(1560,720)`. Die kalibrierte Vorlage verwendet 24 fps. Die Details einschließlich Scrollmessungen, Seitenwechseln und Unsicherheit stehen in [research/calibration.md](research/calibration.md), ohne Prospect-URLs.

Die zwei Prospect-Websites wurden jeweils genau einmal zur Aufnahme aufgerufen. Bei Prospect 1 überschritt der Vollseiten-Screenshot die 20-s-Deadline; ein Headerbild blieb erhalten. Keine erneute Navigation. Für diesen Vergleich wird ausschließlich lokal unter `data/calibration/` eine Rekonstruktion aus vorhandenen Referenzframes genutzt; 72,2 % der Pixel sind belegt: **kein unabhängiger Screenshotvergleich**. Prospect 2 besitzt einen unabhängig aufgenommenen Vollseitenhintergrund. Bei der Bildkontrolle zeigten beide Headeraufnahmen einen CSS-Smooth-Scroll-Fehler; der Code ist korrigiert und lokal einschließlich Bildpixeln geprüft. Wegen des Besuchslimits stammen die Vergleichsheader aus lokalen Referenzframes; die ursprünglichen Header bleiben erhalten. Somit ist auch bei Prospect 2 der Headervergleich nicht unabhängig. Die Vergleichsbilder werden ausschließlich als lokale Pfade dokumentiert; Referenzmedien werden nicht ins Repository oder diesen Bericht eingebettet.

Die Pilot-Quellaufnahme mit 110,848 s und die Referenz mit 110,875 s unterscheiden sich an der letzten 24-fps-Framegrenze. Der erste Pilotlauf wurde durch die Framevalidierung verworfen; der endgültige Lauf verwendet eine lokale 24-fps-H.264/AAC-Basis mit maximal 27 ms Schlussbild-/Audiopadding. Der Ursprung bleibt erhalten. Das Video hat exakt 110,875 s und 2661 Frames; der Container meldet wegen AAC-Padding 110,887333 s. Alle Ausgaben bestehen die ursprünglichen Quell-Dauer-, Frame-, Audio-Kontinuitäts- und IDR-Prüfungen.

Die exakten Seitenwechsel liegen bei 17,500 / 29,041667 / 43,500 / 87,375 s. Der unabhängig gemessene Scrollstand von Prospect 2 erreicht auf Seite 1 bei 17,25 s 5504 px und auf Seite 5 bei 110,75 s 6584 px. Das Registrierungsraster beträgt 8 px; typische Schritte liegen bei 336–392 px. Die Referenzhintergründe erneuern sich effektiv mit 4 Hz. Ursprüngliches Browser-Easing und die Bedeutung der Editor-Marker sind aus diesen Samples nicht eindeutig rekonstruierbar; der Pilot interpoliert die gemessenen Bewegungen mit Smoothstep. Die zwei Referenzen besitzen unterschiedliche Scrollchronologien, sodass ein gemeinsamer Standardverlauf beide nicht exakt nachbildet. Die Grenze ist als `shortcut:` dokumentiert.

| Finaler Vergleich | Renderzeit mit vorhandenem statischem Cache | MP4 |
| --- | ---: | --- |
| Referenz 1 | **6,161 s** | `data/render-tests/tciwZz9Kl8bSS12tOOFkg-1792066306029/video.mp4` |
| Referenz 2 | **6,128 s** | `data/render-tests/tciwZz9Kl8bSS12tOOFkg-1792066296862/video.mp4` |

Der erste normalisierte kalte Lauf einschließlich statischem Cacheaufbau dauerte **54,413 s**, noch vor der lokalen Headerkorrektur. Die Renderzeiten umfassen Vorlagen-/Hashprüfung, Compositing, Concat und Validierung, aber weder die zuvor eingefrorenen Websiteaufnahmen noch die einmalige Quellnormalisierung oder spätere Vergleichsbildextraktion. Sie sind keine Serien-Durchsatzmessung.

Jeweils links Referenz, rechts unser Render, exakt gleiche Zeitpunkte:

| Zeit | Vergleich 1 | Vergleich 2 |
| --- | --- | --- |
| 5 s | `data/calibration/comparison-1-005.png` | `data/calibration/comparison-2-005.png` |
| 23 s | `data/calibration/comparison-1-023.png` | `data/calibration/comparison-2-023.png` |
| 96 s | `data/calibration/comparison-1-096.png` | `data/calibration/comparison-2-096.png` |

Alle sechs Bilder sind 3840×1110 px einschließlich Beschriftungsstreifen und wurden visuell geprüft. Der mittlere absolute RGB-Unterschied auf einer Skala von 0–255 beträgt bei 5/23/96 s für Vergleich 1 **7,721 / 3,422 / 40,865**, für Vergleich 2 **13,571 / 3,417 / 37,882**. Besonders bei 96 s bleiben deutliche Unterschiede durch Scrollchronologie, animierte Inhalte und geänderten Text-/Schriftumbruch sichtbar. **Pixelgleichheit ist nicht erreicht**; die niedrigen Unterschiede des rekonstruierten ersten Hintergrunds sind zudem kein unabhängiger Gütenachweis. Details: `data/calibration/render-summary.json`, `comparison-metrics.json`, `captures.json`, Header-Herkunftsdateien und `pilot-assets.json` mit finalen Assethashes.

## Landing-Screenshots

Desktop **1440×1000**: `data/landing-phase2/desktop.png`; Mobil **390 px breit** als vollständige Seite: `data/landing-phase2/mobile.png`. Geprüft wurden kein horizontaler Überlauf, Vorlagen-Hintergrundfarbe, Titel unter dem Player, Kalender rechts auf Desktop bzw. darunter auf Mobil, Tastaturfokus des CTA und interner Modus ohne zusätzliche Events. Zwei normale Browserkontexte erzeugten zwei VIEWED und genau ein FIRST_VIEWED. Prüfmanifest: `data/landing-phase2/report.json`.

Der echte Server rendert die Pilotvorlage mit ausschließlich im Screenshot-Test ersetzter Domain. Poster stammt aus unserem korrigierten Pilotrender; Mux-Player/CDN und Calendly sind lokale Fakes, sämtliche anderen Browseranfragen werden blockiert. Das ist eine Layout-/Trackingprüfung ohne echtes Playback oder echte Kalenderverfügbarkeit.

Titel, CTA-Beschriftung und Creator fehlen im gelieferten Editor-Draft. Verwendete Annahmen: „Video für {{first_name}}“, „Termin buchen“, „Agentur Consulting“; CTA-Ziel ist die vorhandene Calendly-Adresse. Eine optionale Rückfrage wurde gestellt; es wurde keine Pitchlane-Seite dafür aufgerufen.

## Empfängerkompatibilität und Grenzen

`npm run compat` prüft vier neu erzeugte Trigger, vier tatsächliche anonymisierte native Captures und das vorhandene A2-Sample durch unveränderte Empfängerparser. Kopien der Quellrepos bleiben unter `data/compat/`, ohne Env-/Secretdateien; Ausführung mit `env -i` und OS-Netzwerkverbot. Agency-Extraktionspräfixe werden AST-isoliert vor Settings/DB/Providern ausgeführt. Details und Quellhashes: `data/compat/report.json`.

- Cockpit liest `video.id` statt der nativen `video._id`: `videoId` bleibt bei nativen und eigenen Payloads `null`. Es liest den nativen verschachtelten Kampagnennamen ebenfalls nicht. Die nativen Captures haben kein `video.variables`, weshalb dort auch seine E-Mail fehlt; eigene Imports behalten `variables` gemäß Spec.
- Der Agency-Viewer-Extraktor ignoriert das native Top-Level-`viewerUrl` und liefert sowohl bei Original-Captures als auch eigenen View-Payloads keinen `video_url`. Der Render-Extraktor erhält die dokumentierten Video-/Thumbnailfelder und DFY-Daten. Es wurden keine Aliasfelder als Umgehung ergänzt.
- n8n verarbeitet die nativen `_id`-/`viewerUrl`-Felder; Render-Medien-/DFY-Werte werden für den tatsächlich zuständigen Agency-Parser geprüft.
- Native Originalfixtures existieren nur für VIEWED/FIRST_VIEWED. Bei den übrigen acht Triggern werden die gemeinsame Dokumentstruktur und die dokumentierten Renderfelder geprüft; vollständige native Schlüsselgleichheit ist dafür noch nicht belegt. Interne Herstellerfelder und optionale historische Pipelinefelder fehlen bewusst gemäß Test-Whitelist.

Ungeprüft bleiben Docker-Build und Containerlaufzeit, VPS/Traefik/TLS/DNS, LaunchAgent-Aktivierung, echter Mux-Upload/Player/CDN/Calendly, echte Webhookzustellung sowie Dauerlast. Screenshots und Renderzeiten sind lokale Einzelmessungen unter laufender Fremdlast. Die bekannten nativen Parserlücken und der eingeschränkte erste Prospectvergleich müssen vor einer produktiven Umschaltung berücksichtigt werden. Keine Secrets gelesen, keine gesperrten APIs oder echten Pitchlane-Videoseiten aufgerufen; das E2E-Skript wurde ausschließlich gegen lokale Fakes getestet.
