# ac-video: vorbereiteter Betrieb

Diese Anleitung ist für den späteren Controllerlauf. In Phase 4 wurden weder Docker, DNS, LaunchAgents, produktive Webhooks noch echte Mux-Aufrufe gestartet. Die Beispiele enthalten keine Zugangsdaten. Der Server braucht nur Node 22 und SQLite; ffmpeg, Chromium, Playwright und Mux-Tokens bleiben auf dem Air.

## Hostinger: DNS und Erststart

1. Den geplanten Host `video.agentur-consulting.de` auf die VPS-IP zeigen lassen (A; AAAA nur bei tatsächlich funktionierendem IPv6). Traefik muss Port 80/443 bedienen; das externe Docker-Netz `root_default` und der vorhandene Resolver `mytlschallenge` müssen bestehen.
2. Nur App-Dateien nach `/opt/ac-video` übertragen. Das bestehende Datenverzeichnis niemals durch Quellcode-Synchronisation überschreiben oder mit `rsync --delete` behandeln. `/opt/ac-video/data` vor dem ersten Start anlegen und dem Image-Benutzer UID/GID 1000 übergeben. Bestehende Dateien/Rechte vorher prüfen; keine pauschale rekursive Änderung an fremden Daten.
3. `.env.example` nach `.env` kopieren, `chmod 600 .env` setzen und alle `REPLACE_...`-Werte durch vom Controller bereitgestellte eigene Werte ersetzen. `WORKER_TOKEN` ist auf Server und Air identisch. `API_KEYS` erlaubt eine Kommaliste. Ab Phase 3 ist zusätzlich ein eigenes zufälliges `PREVIEW_SECRET` Pflicht; nicht mit API-/Worker-/Betriebstoken teilen und nur im ac-video-Server hinterlegen. Rotation widerruft alle noch gültigen Vorschau-Tickets. Der Server lädt keine Env-Datei selbst; Compose übergibt `.env`. Keine Mux-Tokens auf dem Server hinterlegen.
4. Beim Controllerlauf in `/opt/ac-video` ausführen:

```sh
docker compose --env-file .env -f compose.hostinger.yml config --quiet
docker compose --env-file .env -f compose.hostinger.yml build
docker compose --env-file .env -f compose.hostinger.yml up -d
docker compose --env-file .env -f compose.hostinger.yml ps
curl --fail --silent --show-error https://video.agentur-consulting.de/healthz
```

`/healthz` prüft SQLite und antwortet mit HTTP 200 und `{"status":"ok"}`; der Docker-Healthcheck verwendet denselben Pfad intern. Es wird kein Serverport nach außen veröffentlicht; nur Traefik erreicht Port 3000. Das Laufzeitimage startet als `node` (1000), nutzt ein schreibgeschütztes Root-Dateisystem und bindet `/opt/ac-video/data` schreibbar unter demselben Pfad ein. `DATA_ROOT_DIR` setzt die erlaubte Datengrenze für den Container; auf dem Air bleibt standardmäßig der externe Phase-1/2-Datenroot aktiv. Der Mount muss vor Start vorhanden sein.

Das Build-Image kompiliert nur den Server-Abhängigkeitsgraph und übernimmt die Bot-UA-Datei. Dev-Abhängigkeiten und Playwright werden vor der Laufzeitstufe entfernt. Compiler und ffmpeg werden nicht ins Laufzeitimage kopiert. Docker-Build und Laufzeit/TLS sind hier noch ungeprüft.

## Phase 3: Plattform-App „Videos“

Die neuen, ausschließlich serviceauthentifizierten Endpunkte liegen unter `/api/platform/v1`; der vollständige Feldvertrag, Import-/Retrygrenzen und Statistiksemantik stehen im [README](README.md#plattformvertrag-apiplatformv1). `/api/public/v1` bleibt Pitchlane-kompatibel, einschließlich der für den Agency-Export wiederhergestellten Medienfelder gerenderter Listenzeilen. DFY-Connect/-Import und produktive Agency-/n8n-Routen werden in dieser Phase nicht umgestellt.

Im später autorisierten Plattformbetrieb `AC_VIDEO_API_ORIGIN=http://ac-video:3000` und `AC_VIDEO_API_KEY` auf einen Wert aus ac-video-`API_KEYS` setzen. Beide Container müssen am vorhandenen externen Docker-Netz `root_default` hängen; ac-video ist dort bereits in Compose konfiguriert. Keine gemeinsame SQLite-Datei mounten. Der Plattformclient muss auf diesen festen Origin beschränkt bleiben, nur `X-Api-Key` verwenden, Redirects ablehnen, 10 s Timeout und höchstens 2 MiB JSON verarbeiten. `PREVIEW_SECRET` und `INTERNAL_VIEW_TOKEN` gehören weder in die Plattform noch in Browsercode. Die Plattform prüft Session, Toolrechte und aktuelle Kundenzuordnung vor jedem Zugriff; der Servicekey selbst enthält keine Nutzerscopes.

Vor einem Phase-3-Release Onlinebackup und Integritätsprüfung wie unten. Beim Start ergänzt der Server die Webhooktabelle um nullable `last_error_at`/`last_error_code` und übernimmt erhaltene Zustellfehler; vorhandene Events und Videos bleiben erhalten. Ein reiner Coderevert auf Phase 2b kann diese zusätzlichen Spalten ignorieren. Weiterhin die dokumentierten Rollbackprüfungen durchführen.

Nach einem später autorisierten Deploy zusätzlich zum echten Player-Smoke: Health prüfen; aus dem Plattformcontainer mit serverseitigem Key Kampagnen, eine Videoliste und Stats (inklusive UTC-Tage `YYYY-MM-DD`, Standard 30, maximal 366) laden; fehlenden Header sowie Query-Key ablehnen lassen. Vorschau-Ticket ausstellen und für genau das Video im neuen Tab öffnen: Hinweis „Vorschau · Tracking deaktiviert“, kein gesetztes Cookie und keine zusätzlichen Events. Falsches Video und abgelaufenes Ticket müssen 403 liefern. Einen synthetischen Dry-Run auf unveränderte Video-/Import-/Eventzahlen prüfen. Retry/Import/Webhook-Schreibsmokes ausschließlich an gesonderten Testdaten nach eigener Betriebsfreigabe durchführen.

## Phase 4: Zustellung, Rollback und Betriebsprüfung

`DISPATCH_ENABLED` steht in `.env.example` auf `1` und wird von Compose an den Server übergeben. Für den Notstopp auf `0` setzen und den Server mit der geänderten Umgebung neu starten; die App lädt die Datei nicht selbst. Neue Zustellungen und Outbox-Claims pausieren ohne Versuchsverbrauch, Pending und Payloads bleiben erhalten. Bereits laufende HTTP-Requests können noch abschließen. Zum Fortsetzen auf `1` setzen und mit der aktualisierten Umgebung starten. Worker und Importe können während einer Zustellpause weiterlaufen, deshalb Queue und Outbox beobachten.

Webhook-POSTs haben 60 s Timeout und 90 s Outbox-Lock. 4xx außer 408/429 sind fachliche Ablehnungen und werden mit ihrem HTTP-Status `rejected`; insbesondere kann der Agency-Rendercallback für Oktober ohne zugehörige Firma korrekt 422 melden. Transportfehler, 5xx, 408/429 behalten den Backoff bis `dead`. Requeue kann Empfängerwirkungen wiederholen; nur nach geklärtem Fehler und anhand eines passenden Zeitfensters auslösen. Hook-URLs und bestehende Callbackauth bleiben exakt erhalten; keine Herkunftsparameter, neuen Tokens oder Anbieterkennung in Reservierungsschlüsseln ergänzen.

Alle folgenden Operationen verwenden serverseitig `X-Api-Key` an `/api/platform/v1`:

| Operation | Vertrag und Zweck |
|---|---|
| `GET /ops` | Queuezahlen `created,queued,rendering,failed,cancelled` und ältestes `created/queued`, Worker `lastClaimAt/lastCompleteAt`, Outbox `pending,dead,rejected` und ältestes Pending sowie `dispatchEnabled`. `sending` zählt als Pending; fehlende Zeiten sind `null`. Keine Ziele oder Payloads. |
| `POST /webhooks/:id/requeue` | Body `{"states":["dead","rejected"],"from":"2026-10-15T00:00:00.000Z","to":"2026-10-15T23:59:59.999Z"}`; inklusive Ereigniszeitfilter, Antwort `{"count":N}`. Nur gewählte terminale Zustände werden `pending` mit `attempts=0` und sofortiger Fälligkeit. Bei pausierter Zustellung bleiben sie erhalten. |
| `POST /campaigns/:id/videos/:videoId/cancel` | Stoppt `created/queued` ohne aktive Lease idempotent mit `{"id":"…","status":"cancelled"}`. Kein Event und kein Zählen als `failed`; Listenfilter, Kampagnenzählung und Statistik führen `cancelled` separat. Aktive oder bereits fertige Jobs lassen sich so nicht abbrechen. |

Für einen Anbieterrollback zuerst den tatsächlichen Produzenten/Worker anhalten und offene ac-video-Aufträge stornieren, bevor dieselbe Population erneut bei Pitchlane eingereicht wird. Die bisherigen Pitchlane-Hooks und Altvideo-Poller bleiben erhalten. `DISPATCH_ENABLED=0` ist ein Zustellstopp und ersetzt keinen Video-Cancel. Bereits laufende Renders sowie bereits zugestellte Wirkungen vor einer Neueinlieferung gesondert abgleichen.

Bei lokalen Workerfehlern vor dem Rendern (abweichende Servervorlage, fehlender Kampagnenordner/Asset oder nicht beschreibbares `DATA_DIR`) meldet der Worker authentifiziert `POST /worker/:id/release` mit `leaseToken`. Die Lease wird freigegeben, der Claimversuch zurückgenommen, der Job bleibt `queued`; neue Claims pausieren 60 s mit sicherem Logeintrag. Nach Korrektur von Mount/Rechten/Vorlage arbeitet der Dauerworker weiter. Tatsächliche Aufnahme-/Renderfehler behalten ihre bestehenden drei Versuche.

## Phase 4: echte MP4 und Bestandsnachzug

Neue Mux-Uploads fordern eine Static Rendition `highest` an. Der Worker wartet zusätzlich zur Asset-Bereitschaft auf deren `ready` und speichert die fertige `https://stream.mux.com/{playbackId}/highest.mp4` beziehungsweise den von Mux gelieferten MP4-Dateinamen als `videoFileUrl`. `backgroundRecordedAt` enthält den tatsächlichen Aufnahmeabschluss, bei Cachetreffern den erhaltenen Cachezeitpunkt. GIF/JPG/PNG-Routen verweisen auf die entsprechenden Mux-Formate; `/thumbnail/:shortId.png` liefert ein PNG-Ziel.

Laut [Mux-Kostenrecherche vom 15.10.2026](../research/mux.md#cold-storage-und-weitere-gebühren) kostet die Erzeugung einer Standard-MP4 nichts zusätzlich; bei 1080p Basic/Plus fallen pro Rendition $0,00075 pro Minute und Monat zusätzlich an. 30.000 gespeicherte Minuten ergeben $22,50/Monat vor Guthaben und weiteren Effekten. MP4-Abrufe verbrauchen Delivery-Minuten und können das Asset wieder aufwärmen. Die HLS-Modelltabellen enthalten diese MP4-Kopie noch nicht; vor einem späteren echten Lauf aktuelle Preise prüfen.

Für bereits gerenderte Assets ohne MP4-URL gibt es einen einmaligen, fortsetzbaren Nachzug auf dem Worker. Nur im später autorisierten Controllerlauf mit bereits bereitgestellter Prozessumgebung `SERVER_URL`, `WORKER_TOKEN`, `DATA_DIR`, `MUX_TOKEN_ID` und `MUX_TOKEN_SECRET` ausführen:

```sh
npm run mux -- backfill-mp4
```

Der Befehl liest die fehlenden fertigen Assets per Worker-API, fordert die Rendition an, wartet und aktualisiert ausschließlich die zugehörige MP4-URL über `POST /worker/:id/mp4`. Er legt keine neuen Videoassets an und sendet keine neuen Renderereignisse. Nach Teilfehlern erneut ausführbar; bereits aktualisierte Assets fehlen im nächsten Durchlauf. Im Rahmen von Phase 4 wurde dieser Weg nur gegen Fake-Mux und eine lokale API geprüft; alte, bereits persistierte Eventpayloads werden nicht umgeschrieben.

Vor einem Upgrade laufende Uploads abgleichen: Alte Uploads ohne Capture-Metadaten können keinen belegten `backgroundRecordedAt` liefern und melden `worker_missing_capture_time`. Sie bleiben ohne Versuchsverbrauch `queued`, mit freigegebener Lease und 60 Sekunden Claimpause; fertige Altassets sind davon beim MP4-Nachzug nicht betroffen. Eine unklare Rendition-Anlage wird im lokalen Ledger festgehalten und anschließend nur abgefragt. Bleibt sie unsichtbar, ist vor erneutem Anfordern ein manueller Abgleich nötig; keine Anlageabsicht ungeprüft löschen.

## Pflicht nach jedem Deploy: echte Player-Wiedergabe

Nach jedem Deploy und Rollback auf dem Air aus dem App-Checkout mit installiertem Playwright/Chromium und den vorhandenen Dev-Abhängigkeiten ausführen. Eine eigene, bereits gerenderte Landingpage als interne Vorschau verwenden (`?internal=` mit dem vom Controller bereitgestellten Token); dadurch entstehen keine View-/Playback-Webhooks. Keine echte Pitchlane-Videoseite verwenden.

```sh
node scripts/smoke-playback.mjs "$AC_VIDEO_INTERNAL_LANDING_URL"
```

Der Smoke-Test lädt das unveränderte CDN-Skript und den echten Player in Chromium, wartet auf die Definition von `mux-player` und prüft je acht Sekunden stumme Wiedergabe auf Desktop (1440 px) und Mobil (390 px). Er meldet `currentTime`, `duration` und CSP-Verletzungen; Desktop-/Mobil-Screenshots und `report.json` landen in einem neuen Verzeichnis unter `data/phase2b/playback-smoke-*`. Interne Querytokens werden nicht ausgegeben. Chromium wird wie beim Renderer gesucht; `CHROMIUM_EXECUTABLE` überschreibt den Pfad. Exit 1 bei nicht geladenem/stehendem Player oder fehlender Dokumentation durch Screenshots: Release erst nach erfolgreicher Wiederholung freigeben; gemeldete CSP-Verletzungen zusätzlich prüfen. Der Test braucht ein Video mit mindestens acht Sekunden verbleibender Laufzeit. In Phase 2b wird das Skript ausschließlich gegen lokale Fake-Seiten ausgeführt; die echte CDN-/Mux-Prüfung ist Aufgabe des autorisierten Controllers nach dem Deploy.

## SQLite-Backup und Wiederherstellung

Wie bei ac-platform muss ein laufender WAL-Datenbestand über die SQLite-Online-Backup-API gesichert werden. Eine alleinige Kopie von `ac-video.sqlite` kann aktuelle Daten aus der WAL-Datei verlieren. Der folgende Controllerbefehl nutzt die SQLite-CLI auf dem Host, deren `.backup` diese API verwendet:

```sh
umask 077
mkdir -p /opt/ac-video/data/backups
ac_video_backup="/opt/ac-video/data/backups/ac-video-$(date -u +%Y%m%dT%H%M%SZ).sqlite"
sqlite3 -readonly /opt/ac-video/data/ac-video.sqlite ".backup '$ac_video_backup'"
sqlite3 -readonly "$ac_video_backup" 'PRAGMA integrity_check; SELECT count(*) FROM videos;'
```

Erwartet wird `ok` und eine plausible Videoanzahl. Vor jedem Release sichern; für den Dauerbetrieb täglich per Controller-Cron sichern, Erfolg und Integrität überwachen und mindestens 14 Tagesstände aufbewahren. Zusätzlich verschlüsselt außerhalb des VPS sichern. Diese Jobs sind vorbereitet zu planen, hier nicht installiert. Backups enthalten personenbezogene Importzeilen, Ziel-URLs und gegebenenfalls Querytokens; restriktive Rechte beibehalten und niemals aus dem Web ausliefern. Kampagnenassets und Mux-Ledger auf dem Air separat unter dem externen Datenroot sichern; sie liegen nicht im Serverimage.

Vor einem Rollback das aktuell laufende Image mit einem zusätzlichen lokalen Tag sichern, z. B. `docker image tag ac-video:phase2 ac-video:rollback-<datum>`, und den vorherigen Tag dokumentieren. Der Rollback verändert keine Kampagnenassets auf dem Air:

1. Aktuellen Datenstand online sichern, Worker anhalten und `docker compose --env-file .env -f compose.hostinger.yml stop ac-video` ausführen.
2. Bei einem reinen Coderevert `AC_VIDEO_IMAGE_TAG` in `.env` auf den erhaltenen vorherigen Tag setzen und `up -d --no-build` ausführen. Vorher dessen Schema-Kompatibilität prüfen.
3. Bei einer erforderlichen Datenrücksetzung zuerst `integrity_check` des gewählten Backups prüfen. Hauptdatei **und** vorhandene `-wal`/`-shm` nach einem neuen Verzeichnis unter `data/backups/replaced-<datum>/` verschieben und erhalten; danach das Backup als `data/ac-video.sqlite` kopieren und UID/GID 1000 setzen. Niemals eine alte WAL neben eine zurückgespielte Hauptdatei legen. Zurücksetzen verwirft zwischenzeitliche Änderungen; der Controller entscheidet dies bewusst.
4. Den passenden Image-Tag mit `up -d --no-build` starten, Healthcheck und authentifizierte Kampagnen-/Videoliste prüfen, erst dann den Worker wieder starten. Erhaltene Datenkopien erst nach gesonderter Prüfung bereinigen.

## Air: LaunchAgent und Worker

`deploy/com.agentur-consulting.ac-video-worker.plist` startet `deploy/worker-launch.sh`. Das Skript prüft Eigentümer und Modus 600 von `~/.config/ac-video/worker.env`, lädt ausschließlich diese vom Controller angelegte Datei und führt den Worker unter `caffeinate -i` aus. Es schreibt nach `$DATA_DIR/logs/worker.log` und `worker-error.log`; ein Absturz wird nach mindestens 10 Sekunden neu gestartet, ein reguläres Beenden nicht. Die externe Platte muss vor Start bereit sein.

Der Controller kopiert `deploy/worker-env.example` nach `~/.config/ac-video/worker.env`, setzt `chmod 600` und ersetzt Platzhalter. `NODE_BIN_DIR` muss den vorhandenen Node-22-Interpreter enthalten (`dirname "$(command -v node)"`); der Beispielpfad entspricht diesem Air. ffmpeg/ffprobe müssen über den ergänzten Homebrew-PATH erreichbar sein. Kampagnen bleiben in `$CAMPAIGNS_DIR/<id>/`; der Worker verweigert von der serverseitigen Vorlage abweichende lokale Assets/Settings.

Erst im später autorisierten Controllerlauf:

```sh
mkdir -p "$HOME/Library/LaunchAgents"
cp deploy/com.agentur-consulting.ac-video-worker.plist "$HOME/Library/LaunchAgents/"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.agentur-consulting.ac-video-worker.plist"
launchctl print "gui/$(id -u)/com.agentur-consulting.ac-video-worker"
```

Zum Anhalten `launchctl bootout "gui/$(id -u)/com.agentur-consulting.ac-video-worker"` verwenden. Bereits laufende Jobs besitzen Leases von 30 Minuten; nach einem harten Abbruch darf der nächste Worker diese erst nach Ablauf übernehmen. Der lokale Mux-Ledger erhält Uploadabsicht/IDs und verhindert erneute Creates nach unklaren Antworten. `WORKER_BATCH_SIZE` begrenzt gleichzeitig aktive Jobs (Standard 8); Render/Screenshot/Upload-Parallelität bleibt 2/3/3. Asset-Verarbeitung bei Mux belegt keinen Uploadslot. Die Logdateien nach Bedarf bei gestopptem Worker reversibel archivieren; automatische Logrotation ist noch nicht eingerichtet.

## Lokaler End-to-End-Lauf (Controller)

`scripts/e2e-local.sh` liest `MUX_TOKEN_ID`/`MUX_TOKEN_SECRET` ausschließlich aus der Prozessumgebung; es lädt keine Secretdatei und startet echten Mux nur im späteren Controllerlauf. Der Aufruf startet eine frische, nur an `127.0.0.1` gebundene Serverinstanz auf Port 3012, ohne registrierte Webhookziele, unter `$DATA_DIR/e2e-local/run-*/`. Die Pilotvorlage und ihre referenzierten Assets werden dort als lokale Kopie mit leerer Domain abgelegt; die Originalkampagne bleibt erhalten. Danach: `campaign push`, Import genau eines Testvideos mit `website_0 = website_4 = https://www.agentur-consulting.de`, `worker once`, Prüfung auf `RENDERED` und Ausgabe von Landingpage-URL mit `?internal=` sowie GIF-URL. Die URLs und Server-PID stehen ebenfalls in `result.json` (Modus 600). Das Skript fordert die Landingpage/GIF nicht an und löst keine Views aus.

```sh
# Nur beim später ausdrücklich autorisierten echten Lauf, mit bereits gesetzter Mux-Umgebung:
./scripts/e2e-local.sh
```

Bei Erfolg bleibt der lokale Server für die Kontrolle verfügbar; mit der ausgegebenen PID beenden. `E2E_STOP_SERVER=1` beendet ihn auch bei Erfolg. Fehler beenden den gestarteten Server. Logs liegen im ausgegebenen `runDir`. `E2E_PORT` wählt einen anderen freien lokalen Port. Nur Offline-Tests setzen `MUX_BASE_URL` auf lokalen Fake-Mux sowie `E2E_CAMPAIGN_DIR`/`E2E_WEBSITE_URL` auf eine synthetische lokale Vorlage/Website; externe Overrides für Fake-Mux/Testwebsite werden abgewiesen. Der vorhandene Offline-Test führt das Shellskript mit synthetischem Render und Fake-Mux aus.

## Webhook-Migration

`scripts/migrate-webhooks.ts` liest eine bereits exportierte JSON-Datei im Rootarrayformat von `GET /webhooks`. Es kontaktiert ausschließlich die eigene API, niemals Pitchlane oder ein Webhookziel. Export und Vergleich behandeln Trigger, vollständige Ziel-URL und Kampagnenbindung als Identität; IDs des alten Anbieters werden nicht übertragen. Alle Eingaben werden vor dem ersten Request validiert, Duplikate entfernt, vorhandene Hooks übersprungen. Ausgabe maskiert Pfad und Query jeder Ziel-URL.

```sh
# SERVER_URL und API_KEY (oder erster Wert aus API_KEYS) aus bereits gesetzter Controller-Umgebung:
node --import tsx scripts/migrate-webhooks.ts /pfad/im/datenroot/webhooks.json
# Erst nach Prüfung des Dry-Runs schreiben:
node --import tsx scripts/migrate-webhooks.ts /pfad/im/datenroot/webhooks.json --apply
```

Der Standardlauf ist ein Dry-Run mit authentifiziertem GET zur Bestandsprüfung. `--apply` legt globale Hooks unter `/webhooks`, gebundene unter `/campaigns/:id/webhooks` an. Kampagnen vorher pushen. Teilfehler sind durch erneuten Lauf fortsetzbar; das Skript entfernt oder verändert keine bestehenden Hooks. Neue produktive Ziele dürfen erst nach gesonderter Controllerfreigabe aktiviert werden, weil anschließend echte Events zugestellt würden. Im Rahmen dieser Umsetzung wurden ausschließlich lokale Fake-API-Tests verwendet.

## VPS: Wächter für den Worker

`deploy/ac-video-waechter.py` (nur Python-Standardbibliothek) läuft auf dem VPS, weil ein Wächter auf dem Air mit dem Air ausfiele. Er liest den ersten Wert von `API_KEYS` aus `/opt/ac-video/.env`, fragt `GET /api/platform/v1/ops` ab und meldet per `/usr/local/sbin/ops-alert`. Der Schlüssel erscheint nie in Ausgabe oder Logs. Einrichtung im autorisierten Controllerlauf:

```sh
install -m 755 deploy/ac-video-waechter.py /usr/local/sbin/ops-ac-video-waechter
install -m 644 deploy/ac-video-waechter.service deploy/ac-video-waechter.timer deploy/ac-video-waechter-alarm.service /etc/systemd/system/
mkdir -p /var/lib/ac-video-waechter
systemctl daemon-reload
systemctl enable --now ac-video-waechter.timer
```

Der Timer läuft alle 5 Minuten. Die drei Meldungen und ihre Bedeutung:

- `ac-video steht: <n> Videos warten, seit <m> Minuten keine Bewegung. Bitte den Worker auf dem Air prüfen.` — Es warten Videos, aber seit mindestens 15 Minuten gab es weder Claim noch Abschluss (`AC_VIDEO_WAECHTER_MINUTEN` überschreibt die Schwelle). Den Worker auf dem Air prüfen und neu starten.
- `ac-video antwortet nicht. Videos können gerade nicht erstellt werden. Bitte den Server prüfen.` — Zwei Abrufe in Folge scheiterten oder lieferten kein gültiges JSON; ein einzelner Fehlschlag (z. B. kurzer Deploy) meldet nichts. Den Server und Deploy-Status prüfen.
- `ac-video läuft wieder.` — Einmalige Entwarnung, sobald nach einer Meldung wieder Bewegung stattfindet oder der Server wieder antwortet.

Solange ein Zustand anhält, wiederholt sich die Meldung nach 60 Minuten. Wartet nichts, meldet der Wächter nie, egal wie alt die Zeitstempel sind. Schlägt ein Lauf selbst fehl (z. B. fehlende `.env` oder fehlgeschlagener Versand), meldet `ac-video-waechter-alarm.service` per `OnFailure`, dass der Wächter gerade nicht läuft. Pfade und Basis-URL sind per `AC_VIDEO_ENV_FILE`, `AC_VIDEO_URL`, `AC_VIDEO_WAECHTER_STATE` und `OPS_ALERT_BIN` überschreibbar.

Der Wächter meldet zusätzlich `ac-video: <n> Videos warten seit über 24 Stunden auf einen freien Rechner. Bitte den Freigabe-Timer auf dem Air prüfen.`, sobald das älteste zurückgestellte Video (`ops`-Felder `queue.deferred`, `queue.oldestDeferredAt`) älter als 24 Stunden ist. Gleiche Entwarnung und Wiederholung wie oben. Zurückgestellte Videos zählen nicht als wartend für den Stillstands-Alarm.

Verlorene Zuschauer-Signale meldet der Wächter je neuem Fall genau einmal, ohne Entwarnung und ohne Wiederholung: Steigt `outbox.rejected + outbox.dead` aus der `ops`-Antwort, meldet er `ac-video: <n> Zuschauer-Signal(e) nicht zugestellt (Bridge lehnte ab oder war nicht erreichbar). Bitte Outbox/View-Bridge prüfen, damit kein Zuschauer verloren geht.` Steigt die Zahl der Einträge mit `status` `dead`/`halted` in der Bridge-Warteschlange (`AC_VIDEO_VIEWER_QUEUE_DB`, Standard `/var/lib/agency-anreicherung/private/okt30k/viewer-crm-state/october_bridge_state.sqlite3`, nur lesend geöffnet), meldet er `View-Bridge: <n> Zuschauer-Ereignis(se) nicht an n8n/Close weitergeleitet (<status>). Bitte Warteschlange prüfen und nachliefern.` Fehlt die Bridge-Datei, wird dieser Teil still übersprungen; der erste Lauf speichert nur die Stände, sinkende Stände werden still übernommen.

## Air: zurückgestellter Retry bei ruhigem Rechner

Scheitert ein Video ausgewählter Kampagnen dreimal mit `render_failed`, wird es nicht `failed`, sondern `deferred` zurückgestellt. Nach außen (Public-API) meldet es `QUEUED`, damit der Feeder den Lead nicht verwirft; die Platform-API zeigt `deferred` als eigenen Status mit Zählung und Statusfilter. `website_unreachable` scheitert weiter endgültig. Die Auswahl steht in der Server-Umgebung als `DEFERRED_RETRY_CAMPAIGNS` (kommagetrennte Kampagnen-IDs, z. B. `geo-fallback-20261105`); leer oder fehlend schaltet die Funktion ab. Nicht in `campaign.json` eintragen, sonst meldet der Worker `campaign_template_mismatch`. Die Testkampagne `geo1000-test-20261105` bleibt draußen.

`deploy/ac-video-retry-release.py` (nur Python-Standardbibliothek) gibt zurückgestellte Videos frei, wenn das Air ruhig ist. Es liest `SERVER_URL` und `API_KEY` aus `~/.config/ac-video/controller.env` (`--env-file` überschreibt den Pfad; der Schlüssel erscheint nie in Ausgabe oder Logs). Pro Lauf und Kampagne (`--campaign`, mehrfach erlaubt): Liegt die 5-Minuten-Last über `--max-load` (Standard 10), geschieht nichts. Wartet in der Kampagne noch etwas (`queued`/`rendering` in der Kampagnen-Zählung), geschieht nichts — neue Videos haben Vorrang. Ist dagegen das älteste zurückgestellte Video älter als `--force-after-hours` (Standard 20 Stunden, Quelle `ops.queue.oldestDeferredAt`, einmal je Lauf abgefragt), wird auch bei hoher Last oder wartender Queue freigegeben; die Zeile trägt dann `"forced": true`, sonst `"forced": false`. Sonst werden bis zu `--batch` (Standard 6) der ältesten zurückgestellten Videos freigegeben (`queued` mit genau einem verbleibenden Versuch); jede Kampagne schreibt eine JSON-Zeile mit Zeit, Last, freigegebenen und verbleibenden Videos nach stdout. Fehler liefern Exit-Code ungleich 0. Manuell prüfbar mit `python3 deploy/ac-video-retry-release.py --self-test` (ohne Netzzugriffe). Die Freigabe geht auch einzeln per `POST /api/platform/v1/campaigns/<id>/deferred/release` mit `{"limit": n}` (1–50, Antwort `{released, remaining}`) oder per vorhandenem Video-`retry`.

Erst im später autorisierten Controllerlauf auf dem Air installieren (Vorlage `deploy/com.agentur-consulting.ac-video-retry-release.plist`, alle 10 Minuten, alles unter `~/ac-video-worker`, weil launchd nicht auf `/Volumes/Untitled` zugreifen darf):

```sh
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/ac-video-worker/data/logs"
cp deploy/com.agentur-consulting.ac-video-retry-release.plist "$HOME/Library/LaunchAgents/"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.agentur-consulting.ac-video-retry-release.plist"
```

Rückweg: `DEFERRED_RETRY_CAMPAIGNS` auf dem Server leeren (neue Videos scheitern dann wieder sofort endgültig), danach alle noch `deferred` liegenden Videos per Freigabe-Endpunkt oder `retry` abarbeiten, bis die Zählung 0 zeigt. Niemals `deferred` Videos liegen lassen — sie würden ewig als wartend gemeldet.

## VPS: Mux-Aufbewahrung 90 Tage

Mux-Videos von ac-video werden 90 Tage aufbewahrt, danach gelöscht (Entscheidung Alexander 10.11.2026). `deploy/ac-video-aufbewahrung.py` (nur Python-Standardbibliothek) läuft täglich auf dem VPS: Videos mit `created_ms` älter als `--days` (Standard 90), die noch nicht `expired` sind und ein Mux-Asset oder ein GIF haben, werden bei Mux gelöscht (`DELETE` pro Asset), ihr GIF wird entfernt und die DB-Zeile auf `expired` gesetzt (`playbackId`, `muxAssetId`, `videoFileUrl` raus, `expiredAt` rein, Lease leer). Die Zeile mit Events und Statistik bleibt erhalten; die Seite antwortet 410, Thumbnails 404.

Im selben Mux-Konto liegen fremde Assets (Website, Lernplattform, Recorder `vk-clip:`, insgesamt ~1.750 Stück). Der Job löscht ausschließlich Assets, deren `muxAssetId` in der ac-video-DB steht — er listet nie bei Mux und fasst nichts an, das nicht in der DB steht.

Der Mux-Zugang kommt aus `MUX_TOKEN_ID`/`MUX_TOKEN_SECRET` in `/opt/ac-video/.env` (per `EnvironmentFile` der Unit; fehlen sie, scheitert der Lauf mit Exit 1 und die Alarm-Unit meldet). Die Zugangsdaten erscheinen nie in Ausgabe oder Logs. Prüfung ohne Netz: `python3 deploy/ac-video-aufbewahrung.py --self-test`. Trockenlauf auf dem VPS (braucht keine Zugangsdaten, ändert nichts, nennt Fällige und Minuten aus `duration_sec`):

```sh
/usr/local/sbin/ops-ac-video-aufbewahrung --dry-run
```

Erst im später autorisierten Controllerlauf installieren:

```sh
install -m 755 deploy/ac-video-aufbewahrung.py /usr/local/sbin/ops-ac-video-aufbewahrung
install -m 644 deploy/ac-video-aufbewahrung.service deploy/ac-video-aufbewahrung.timer deploy/ac-video-aufbewahrung-alarm.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ac-video-aufbewahrung.timer
```

Der Timer läuft täglich 03:40 UTC (`Persistent=true`), höchstens `--limit` (Standard 500) Videos je Lauf, älteste zuerst. Jeder Lauf schreibt eine JSON-Zeile (`zeit`, `cutoff`, `geprueft`, `abgelaufen`, `mux_geloescht`, `mux_404`, `gif_geloescht`, `fehler`) nach stdout. Mux-Status außer 204/404 lassen die DB-Zeile unverändert und liefern am Ende Exit ungleich 0; dann meldet `ac-video-aufbewahrung-alarm.service` per `OnFailure` über `ops-alert --handlung`.

Rückweg: Timer stoppen (`systemctl disable --now ac-video-aufbewahrung.timer`). Bereits gelöschte Mux-Assets sind endgültig weg; betroffene DB-Zeilen bleiben `expired` mit ihren Events.
