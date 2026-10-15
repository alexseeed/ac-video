Phase 2b · Abschlussbericht vom 15.10.2026

Arbeitsstand: Branch `phase2`, Ausgangs-HEAD `583889f`. Änderungen liegen uncommittet im Arbeitsverzeichnis. Vorgehen nach [Ponytail full](https://github.com/dietrichgebert/ponytail/blob/main/skills/ponytail/SKILL.md): Aufrufer, Worker-/Store-Datenfluss, Fixtures, Konfiguration und beide Specs vor der Umsetzung geprüft. Keine neuen Abhängigkeiten, kein Push, Branchwechsel oder Deployment; keine Secretdateien gelesen und keine echten Mux-, Pitchlane-, CRM- oder Webhook-APIs benutzt. Laufzeitdaten und Artefakte liegen ausschließlich im vorgegebenen externen Datenroot.

**Änderungen und Regressionen**

1. `src/render.ts`: Lazy-Scroll wartet je Schritt bis zu 250 ms auf Reveals. Anschließend werden CSS-Animationen und Transitions abgeschaltet. Unsichtbare, tatsächlich bemessene Inhaltselemente erhalten `opacity:1`, `visibility:visible` und `transform:none`. Navigation/Header, Dialoge, Menüs, `aria-hidden`, `hidden`, Cookie-/Consent-Bereiche und feste Overlays bleiben ausgenommen; auch ursprünglich verborgene Menü-Unterbäume mit explizit sichtbaren Kindern bleiben verborgen.
2. Die echte Website offenbarte zusätzlich große Sticky-Container für Hero und Leistungen. Die bisherige pauschale Fixed-/Sticky-Ausblendung entfernte diese Hauptinhalte. Breite, hohe Sticky-Inhaltsbereiche werden jetzt auf `position:relative` gesetzt. Absolute Carousel-Panels behalten einen sichtbaren Zustand oder zeigen bei vollständig verborgener Gruppe nur den ersten Zustand. Dazu bestehen lokale Pixeltests für Inhalt, Overlay und beide Carousel-Zustände. Die begrenzten Heuristiken sind als `shortcut:` kommentiert.
3. Header werden isoliert aufgenommen: Inhalte außerhalb des Header-Baums werden vorübergehend transparent, Hintergründe der Vorfahren entfernt und die berechnete Body-/HTML-Hintergrundfarbe verwendet; bei transparenten Seiten greift Weiß. Originale Inline-Styles werden anschließend vollständig wiederhergestellt. Das funktioniert auch gegen Inline-`!important` und erhält verborgene Header-Menüs. Ein Pixeltest nimmt denselben halbtransparenten Backdrop-Header über schwarzem und weißem Seiteninhalt auf und verlangt identische Header-Pixel sowie unveränderte Vollseiten-Hintergründe.
4. `SCREENSHOT_TIMEOUT_MS` konfiguriert die gemeinsame Deadline für Navigation, Lazy-Scroll und Aufnahme; Standard **45000 ms**. Ungültige Werte werden abgewiesen. Reine Zeitlimits und Aufnahme-/Browserfehler ergeben `render_failed`; DNS-/Verbindungsfehler, HTTP ≥ 400 und fehlende Response ergeben `website_unreachable`. Worker/Store reihen Renderfehler bis zum dritten Versuch erneut ein, ohne `VIDEO_UNRENDERABLE`; echte Nichterreichbarkeit behält den Trigger genau einmal. README und Worker-Env-Beispiel dokumentieren die Einstellung. Die Rendercache-Version wurde erhöht, damit alte statische URL-Aufnahmen nicht wiederverwendet werden; bestehende Caches bleiben erhalten.
5. Tests verwenden eine Mock-Uhr für die gemeinsame Deadline und gesteuerte Freigaben für sechs Worker-Jobs. Sie prüfen verbleibendes Zeitbudget, Nachclaimen während zwei andere Jobs noch warten und freie Upload-Slots beim Asset-Warten. Tatsächliche Browser-Fixtures erhalten 120 s Capture-Budget; E2E-/Smoke-Testhüllen bis 300 s. Diese Grenzen gelten ausschließlich in Tests. Ein Vorlauf scheiterte unter Fremdlast tatsächlich am alten E2E-Limit von 120 s; sein eigens gestarteter Prozessbaum wurde beendet und die Daten erhalten. Nach der Korrektur folgten die beiden unten dokumentierten grünen Gesamtläufe.
6. `scripts/smoke-playback.mjs <landingUrl>` verwendet echtes Chromium und denselben Executable-Fallback wie der Renderer. Es wartet auf `mux-player`, spielt je acht Sekunden stumm auf Desktop/Mobil, meldet `currentTime`, `duration` und CSP-Verletzungen, speichert Bilder/JSON und endet bei fehlendem oder stehendem Player mit Exit 1. Die Offline-Tests verwenden einen lokalen Fake-Mux-Player mit echtem lokal erzeugtem H.264-Video sowie CSP-/Stillstands-/404-Negativfälle. Der vorliegende HEAD pinnte bereits **3.13.4**; Version und URL sind jetzt Konstanten, und ein Offline-Test vergleicht die exakte HTML-Skript-URL damit. `DEPLOYMENT.md` verlangt den echten Smoke-Test nach jedem Deploy und Rollback im autorisierten Controllerlauf.

**Abschlussprüfungen**

Die beiden `npm test`-Läufe erfolgten direkt hintereinander auf dem letzten Implementierungsstand. `TMPDIR` lag im Datenroot; `TSX_DISABLE_CACHE=1` verhindert zusätzlichen Transform-Cache außerhalb dieser Ablage.

| Befehl | Ergebnis | Vollständige Ausgabe |
| --- | --- | --- |
| `npm test`, Lauf 1 | Exit 0, 57/57, 254,110 s | [npm-test-acceptance1.log](../data/phase2b/npm-test-acceptance1.log) |
| `npm test`, Lauf 2 | Exit 0, 57/57, 307,815 s | [npm-test-acceptance2.log](../data/phase2b/npm-test-acceptance2.log) |
| `npm run compat` | Exit 0, PASS | [npm-compat.log](../data/phase2b/npm-compat.log) |
| `npm run check` | Exit 0, `tsc --noEmit` ohne Fehler | [npm-check.log](../data/phase2b/npm-check.log) |
| `git diff --check` | Ohne Fehler | Arbeitsverzeichnis geprüft |

Gemeinsame TAP-Zähler beider Abnahmeläufe:

```text
1..49
# tests 57
# suites 0
# pass 57
# fail 0
# cancelled 0
# skipped 0
# todo 0
```

Kompatibilitätsausgabe:

```text
compat: PASS — 4 server-generated triggers + 4 native captures + observed A2 sample through unchanged recipient parsers; native Cockpit gaps recorded
```

Der vollständige Parserbericht liegt unter [data/compat/report.json](../data/compat/report.json). Produktive Empfänger wurden nicht aufgerufen. Die MockTimers-Warnung des Node-Testlaufs ist erwartbar; es wurden keine Tests ausgelassen.

**Pilot-Render und Kontrollbilder**

Die Website wurde nach den lokal getesteten Korrekturen mit dem tatsächlichen Screenshotter aufgenommen. Bei der abschließenden Aufnahme waren nur GET/HEAD an `www.agentur-consulting.de` und `agentur-consulting.de` erlaubt; Drittanbieter-Hosts wurden blockiert. Capture-Budget unter der hohen Fremdlast: explizit 120 s. Der Produktionsstandard bleibt 45 s. Die gespeicherte Aufnahme wurde anschließend ohne erneuten Websiteabruf gerendert:

```sh
SCREENSHOT_TIMEOUT_MS=120000 ./bin/campaign render-test \
  /Volumes/Untitled/Codex/pitchlane-clone-20261015/data/campaigns/tciwZz9Kl8bSS12tOOFkg \
  --website https://www.agentur-consulting.de \
  --screenshot /Volumes/Untitled/Codex/pitchlane-clone-20261015/data/phase2b/agency-v3.png
```

Endgültiges MP4: [video.mp4](../data/render-tests/tciwZz9Kl8bSS12tOOFkg-1792069831501/video.mp4). Renderermessung **96,706 s**, bei vorbereitetem statischem Cache und zuvor separat erstellter Website-Aufnahme; die Aufnahmezeit ist darin nicht enthalten. [CLI-Ausgabe](../data/phase2b/pilot-v3.log), [stderr](../data/phase2b/pilot-v3.stderr.log), [ffprobe](../data/phase2b/pilot-v3-probe.json).

Validiert: H.264, 1920×1080, 24 fps, **2661 Frames**, Videodauer 110,875 s; AAC und Gesamtdauer 110,887333 s. Die integrierte Renderprüfung bestätigt Streamzahl, Zeitstempel, Segment-IDRs und durchgehende Audio-/Videopakete.

| Zeitpunkt | Endgültiges Kontrollbild | Sichtprüfung |
| --- | --- | --- |
| 0,5 s | [control-v3-000.5.png](../data/phase2b/control-v3-000.5.png) | Überschrift, Einleitung und Logos sichtbar |
| 5 s | [control-v3-005.png](../data/phase2b/control-v3-005.png) | Hero-Video im zuvor ausgeblendeten Sticky-Inhalt sichtbar |
| 97 s | [control-v3-097.png](../data/phase2b/control-v3-097.png) | Leistungen lesbar, Carousel-Panels ohne Textüberlagerung; Header ohne fremden Bildstreifen |

Aufnahme und separater Header: [agency-v3.png](../data/phase2b/agency-v3.png), [agency-v3.png.header.png](../data/phase2b/agency-v3.png.header.png), [Metadaten](../data/phase2b/agency-v3.png.capture.json), Headerhöhe 79 px. Die früheren Render-/Bildvorläufe unter `data/phase2b/` bleiben zur Nachvollziehbarkeit erhalten; maßgeblich sind die hier verlinkten `v3`-Artefakte. Zusätzliche Kontrollen waren nötig, weil erst die echte Website die Sticky-Inhalts- und Carousel-Fälle sichtbar machte.

**Playback-Smoke, ausschließlich lokal ausgeführt**

Ein erfolgreicher nativer Offline-Lauf aus der abschließenden Testsuite: [report.json](../data/phase2b/playback-smoke-f4Wa1k/report.json), [Desktop](../data/phase2b/playback-smoke-f4Wa1k/desktop.png), [Mobil](../data/phase2b/playback-smoke-f4Wa1k/mobile.png). Desktop: `currentTime=8.146711`, `duration=20`, Fortschritt `8.112743 s`; Mobil: `8.052525`, `20`, `8.019187 s`. Beide ohne CSP-Verletzungen. Negative Tests bestätigen fehlende Player-Definition, CSP-Blockierung, Stillstand und CLI-Exit 1. Die CDN-Datei und echte Mux-Wiedergabe wurden hierbei nicht angefordert.

**Ungeprüfte Punkte und verbleibende Risiken**

- Echte CDN-/Mux-Wiedergabe, weitere reale AOS-/Webflow-/Framer-Seiten, produktive Webhooks sowie Deployment/TLS bleiben ungeprüft. Der verpflichtende echte Playback-Smoke ist für den später autorisierten Controllerlauf dokumentiert.
- Sticky-Inhaltserkennung, Headergrenze von 220 px und Carousel-Auswahl sind begrenzte, kommentierte Heuristiken. Schmale Sticky-Inhalte, anders aufgebaute Carousels, Shadow-DOM-/Canvas-Reveals und vollständig außerhalb der Seite transformierte Inhalte sind nicht umfassend abgedeckt. Hohe Scroll-Abstandsflächen der Website bleiben im statischen Screenshot bestehen; vollständige scrollabhängige Choreografie wird nicht rekonstruiert.
- Unter der gemessenen Fremdlast (zeitweise Load Average 168,35 / 174,08 / 139,63) benötigte eine lokale 8000-px-Aufnahme im gezielten Vorlauf rund 52 s. Auch 45 s können daher unter extremer Last überschritten werden; das erzeugt jetzt den gewünschten Render-Retry und lässt sich per Env erhöhen. Die Renderzeit mit eingefrorener Aufnahme ist kein Benchmark eines vollständigen frischen Website-Laufs.

Bei einer zu breiten Prozessdiagnose eines Unterlaufs wurden unbeabsichtigt möglicherweise sensible fremde Kommandozeilen-Metadaten in einer Toolausgabe sichtbar. Die Diagnose wurde beendet; es wurden keine Secretdateien gelesen und solche Werte weder verwendet noch in Repository oder Datenartefakte übernommen. Die spätere Bereinigung des fehlgeschlagenen eigenen Testlaufs nutzte ausschließlich dessen Logdatei als Prozessnachweis sowie PID-/PPID-Metadaten, ohne fremde Prozessargumente auszulesen.
