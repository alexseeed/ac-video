# Pilotkalibrierung, 15.10.2026

Alle Referenzinhalte und Messartefakte bleiben ausschließlich unter `../data/calibration/`.
Keine Prospect-URLs oder Videoinhalte werden in dieses Dokument übernommen.

## Methode und Grenzen

Beide lokalen Referenzdateien wurden mit ffprobe und ffmpeg ausgewertet. Pillow 12.3.0 war bereits installiert; numpy nicht. Es wurden keine zusätzlichen Abhängigkeiten installiert. Jeder der zwei autorisierten Prospects wurde genau einmal mit einem neuen Playwright-Kontext navigiert. Spätere Render verwenden ausschließlich `campaign render-test --screenshot` mit den eingefrorenen Dateien. `captures.json` dokumentiert die Ergebnisse; das Capture-Skript verweigert bei vorhandenem Checkpoint weitere Aufrufe.

Prospect 2 lieferte einen unabhängigen Screenshot von 1920×8000 px. Bei Prospect 1 wurde innerhalb der 20-s-Grenze nur ein Headerbild geschrieben; die vollständige Aufnahme lief in die Deadline. Es gab keinen erneuten Aufruf. Für die ausdrücklich lokale Kalibrierung wurde deshalb ein 1920×8000-px-Mosaik aus den lokalen Referenzframes rekonstruiert, mit ausgeblendeter Facecam-/Widgetfläche. Die Abdeckungsmaske enthält 72,2 % beobachtete Pixel. Diese Aufnahme ist **kein unabhängiger Vergleich** und darf nicht als Produktionsasset verwendet werden.

Die visuelle Kontrolle deckte zusätzlich auf, dass CSS `scroll-behavior:smooth` die ursprüngliche Rückkehr nach oben verzögerte und beide Live-Headerbilder verfälschte. Der Screenshotter scrollt jetzt ausdrücklich instant, nimmt den fixierten Header im gescrollten Zustand separat auf und kehrt anschließend instant nach oben zurück. Ein Offline-Test enthält CSS Smooth-Scroll und ein erst durch IntersectionObserver geladenes Bild. Wegen des einmaligen Besuchslimits wurden die zwei Header für die lokalen Vergleichsrender aus den lokalen Referenzframes bei 5 s geschnitten. Originale Live-Header und separate Herkunftsdateien bleiben erhalten. **Prospect 2 hat damit einen unabhängig aufgenommenen Hintergrund, aber keinen unabhängigen Headervergleich.**

## Geometrie und Zeit

| Messgröße | Ergebnis |
| --- | --- |
| Referenzausgabe | 1920×1080, H.264/AAC, 24/1 fps, 2661 Videoframes, 110,875 s Video |
| Facecam | 300×300 px, Mittelpunkt (1709,5; 869,5), links 1560, oben 720 |
| Abstand rechts/unten | jeweils 60 px; Durchmesser 15,625 % und Rand 3,125 % der Ausgabebreite |
| Kreisrand | keine zusätzliche sichtbare Kontur; Pixel-/Codecunsicherheit ca. 1–2 px |
| Schatten | sichtbarer Abfall bis ca. 20 px außerhalb des Kreises; angenähert mit Gauß-Sigma 8 px und Alpha 0,25 |
| Header | Referenz 1: 72 px, Referenz 2: 83 px; separat über dem Hintergrund |
| Bild der zweiten Seite | 1924×1008; proportional 1920×1006, mittig mit ca. 37 px dunklem Letterbox oben/unten |

Am weißen Hintergrund von Referenz 1 bei 5 s fällt die Luminanz am Kreismittelpunkt unterhalb der Facecam von 234 bei y=1030 auf 252 bei y=1040; der Hintergrund liegt bei 255. Das ist eine quantitative Schattenmessung, kein exakter Nachbau des ursprünglichen CSS-Schattens. Unsere Alphamaske besitzt einen expliziten 2-px-Übergang statt einer binären Treppenkante.

Die echten Seitenwechsel wurden anhand der maximalen Differenz aufeinanderfolgender 24-fps-Frames bestimmt, jeweils ohne Facecamfläche:

| Wechsel | Frame | Zeit in s | mittlere Luminanzdifferenz |
| --- | ---: | ---: | ---: |
| Seite 1 → 2 | 420 | 17,500000 | 178,668 |
| Seite 2 → 3 | 697 | 29,041667 | 33,600 |
| Seite 3 → 4 | 1044 | 43,500000 | 40,197 |
| Seite 4 → 5 | 2097 | 87,375000 | 155,512 |

Die VP8-/Opus-Rohaufnahme ist 110,848 s lang und nicht auf 24-fps-Grenzen ausgerichtet. Ein erster Sicherheitslauf mit unverändertem Rohvideo und 2661 Zielbildern wurde von der bestehenden Renderprüfung abgelehnt; die unvollständige Ausgabe wurde entfernt. Die Pilotvorlage verwendet deshalb `base.mp4`, eine lokale 24-fps-H.264/AAC-Ableitung mit Ziel 110,875 s und maximal 27 ms geklontem Schlussbild/Stille. Die unveränderte Kopie `base.webm` bleibt erhalten. ffprobe meldet für die Ableitung 110,875 s Videostream und wegen AAC-Padding 110,887333 s Container. Die gemeinsame Quell-Dauer-/Frame-/Audioprüfung wurde nicht abgeschwächt.

## Scrollverlauf

Die Seitenposition wurde bei 4 Hz aus 240×135-Luminanzframes gegen den unabhängig aufgenommenen Vollseitenhintergrund von Prospect 2 gesucht. Messfenster: x=45…190, y=15…95, damit Header und Facecam nicht in den Vergleich eingehen; Rasterauflösung 8 Ausgabepixel. Zusätzlich wurden benachbarte Referenzframes gegeneinander registriert. Zwischen absolutem und relativem Verfahren beträgt die mediane Positionsabweichung 8 px, maximal 136 px bei stark veränderlichem Seiteninhalt. Der mediane absolute Luminanzfehler über die untersuchten Zeitpunkte beträgt 9,369 von 255. Websiteanimationen und der zeitliche Abstand zwischen Referenz und neuer Aufnahme begrenzen die Genauigkeit.

| Zeitpunkt | Seite | Position Prospect 2, px |
| --- | --- | ---: |
| 0,00 | 1 | 0 |
| 5,00 | 1 | 1112 |
| 10,00 | 1 | 2936 |
| 15,00 | 1 | 4792 |
| 17,25 | 1 | 5504 |
| 88,00 | 5 | 0 |
| 95,00 | 5 | 2512 |
| 100,00 | 5 | 3968 |
| 105,00 | 5 | 5208 |
| 110,75 | 5 | 6584 |

Der Seitenwechsel setzt den Scrollstand zurück. Häufige aggregierte Schritte liegen bei ca. 336–392 px; sie haben keine feste, durch alle Seiten garantierte Weite. Die Pilotvorlage enthält 37 bzw. 47 explizite Bewegungen in seitenlokalen Sekunden. Veränderungen unter 24 px werden als Messjitter verworfen; die Position ist auf den verfügbaren Screenshotbereich geklemmt. Seiten 2, 3 und 4 sind mit `scroll: []` vollständig statisch.

Die originalen Hintergrundbilder wiederholen sich sechs 24-fps-Frames lang, also effektiv mit 4 Hz. Beispiel: 384 px von 2,000 bis 2,2083 s, 648 px von 2,250 bis 2,4583 s, 712 px ab 2,500 s. Das Browser-Easing zwischen diesen Abtastungen ist dadurch nicht rekonstruierbar. Unser Renderer setzt die gemessenen Bewegungen per ffmpeg-Zeitausdruck mit Smoothstep (`p²(3−2p)`) um und hält die dazwischenliegenden Pausen. Ohne `scroll` bleibt das bisherige kontinuierliche Scrollen erhalten; `[]` bedeutet Stillstand.

Die Editor-Marker sind **keine verlässlichen Bewegungsintervalle**: beispielsweise ist Referenz 1 von 0–1,25 s bzw. 4,25–5,5 s stationär, während Referenz 2 bereits andere Bewegungszeitpunkte besitzt. Mehrere kurze Markerpaare liegen in Pausen, andere schneiden Bewegungen. Aus den vorhandenen Dateien lässt sich ihre interne Editor-Semantik nicht eindeutig belegen. Deshalb werden weder die Marker wörtlich als Bewegungen interpretiert noch eine erfundene feste Schrittweite angenommen; maßgeblich sind die gemessenen Positionen. Ein gemeinsamer Standardverlauf kann die unterschiedliche dynamische Capture-Chronologie beider Prospects nicht exakt reproduzieren.

`shortcut: Die Pilotbewegungen interpolieren 4-Hz-Screensamples; ursprüngliches Gesture-Easing erst mit höher aufgelöster Capturequelle rekonstruieren.`

## Assets, Reproduktion und verbleibende Prüfung

Die Kampagne liegt validiert unter `../data/campaigns/tciwZz9Kl8bSS12tOOFkg/`. Google Doc war ohne Login sichtbar und wurde einmal öffentlich aufgenommen; Seite 3 verwendet den statischen 1920×1080-Ausschnitt. Seite 4 verwendet eine eigene Aufnahme mit ihrem eigenen wieder eingesetzten Header. Es wurden keine Referenz-Prospectbilder in den Kampagnenordner kopiert.

Die eingeklappte Landing-Konfiguration der Quelle enthielt weder Titelvorlage, CTA-Text noch Creator-Name. Dafür gelten die ausdrücklich dokumentierten Vorgaben `Video für {{first_name}}`, `Termin buchen`, `Agentur Consulting`; CTA und Kalender verwenden die vorhandene Calendly-URL. Farben stammen unverändert aus dem Entwurf.

Reproduzierbare lokale Hilfen: `scripts/calibrate-pilot.py`, `scripts/reconstruct-calibration.py`, `scripts/create-pilot.ts` und `scripts/compare-pilot.py`. Die Capture-Hilfe darf wegen des einmaligen Besuchslimits nicht erneut ausgeführt werden. Resultate und sechs Vergleichsbilder stehen unter `../data/calibration/`; `comparison-metrics.json` enthält Zeiten, Bildpfade, RGB-Abweichungen und die Unabhängigkeitsgrenzen. Kalibrierfehler auf dynamischen Websites, die angenäherte Schattenform, Scrollinterpolation und die nicht unabhängigen Vergleichsanteile bleiben offen. Ein Produktionstest mit Mux oder echten Webhooks wurde nicht durchgeführt.

Die vollständigen finalen Pilotrender bestanden die unveränderten Stream-, Dauer-, Frameabstands-, IDR- und Audiolückenprüfungen. Der erste erfolgreiche kalte Lauf einschließlich des statischen Caches benötigte 54,413 s; er lag vor der Headerkorrektur. Die finalen korrigierten Render mit warmem statischem Cache benötigten 6,161 s für Referenz 1 und 6,128 s für Referenz 2. Alle Messungen fanden unter vorhandener Systemlast statt und sind kein nachgewiesener Dauerdurchsatz; Websitezugriff und echter Upload sind nicht enthalten.

| Vergleichsbild unter `../data/calibration/` | RGB-MAE / 255 |
| --- | ---: |
| `comparison-1-005.png` | 7,721 |
| `comparison-1-023.png` | 3,422 |
| `comparison-1-096.png` | 40,865 |
| `comparison-2-005.png` | 13,571 |
| `comparison-2-023.png` | 3,417 |
| `comparison-2-096.png` | 37,882 |

Je Bild steht links die Referenz und rechts unser Render, bei identischen Zeitpunkten 5, 23 und 96 s. Die höheren Abweichungen bei 96 s sind sichtbar: animierte Bereiche und Textumbrüche unterscheiden sich zwischen Referenz und neuer Websiteaufnahme; zusätzlich gelten die beschriebenen Scroll- und Mosaikgrenzen. Ein eingefrorener Header reproduziert keinen dynamisch wechselnden Backdrop-Blur. Der Bildvergleich ist deshalb ein offengelegter Näherungsvergleich, kein Pixelgleichheitsnachweis.
