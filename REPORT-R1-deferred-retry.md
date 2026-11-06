# REPORT R1: Zurückgestellter Retry für echte Fallback-Videos

Branch `muse/ac-video-deferred-retry`, Basis `geo1000` (9562947).

## Was geändert wurde

- `src/store.ts`: neuer interner Status `deferred`.
  - `DEFERRED_RETRY_CAMPAIGNS` (Server-Env, Kommaliste, Standard leer) wählt Kampagnen.
  - `fail()` und Lease-Ablauf in `claim()` stellen bei `render_failed`/Lease-Ablauf
    (`website_unreachable` ausgenommen, nur ohne `deferredRetryAt`) auf `deferred`
    mit `deferredAt`; kein `VIDEO_UNRENDERABLE`- oder sonstiges Fehlerereignis.
  - `VIDEO_STATUSES`, Kampagnen-`counts`, `platformStats().videos`, `ops.queue`
    (plus `oldestDeferredAt`) und Statusfilter kennen `deferred`.
  - Public-Ansicht meldet `deferred` als `QUEUED` (Feeder wartet weiter);
    Platform-API zeigt `deferred` als eigenen Status.
  - `claim()` sortiert je Priorität frische Videos vor freigegebenen Retries
    (`deferredRetryAt`-Merkmal), dann `created_ms`.
  - Neu `releaseDeferredVideos()`: älteste zuerst, `queued` mit `attempts=2`
    (genau ein Versuch), `deferredRetryAt` gesetzt, Antwort `{released, remaining}`.
  - `cancelVideo` kann `deferred` abbrechen; `retryVideo` kann `deferred`
    neu einreihen (wie `failed`, räumt `deferredAt` weg).
- `src/server.ts`: `POST /api/platform/v1/campaigns/<id>/deferred/release`
  (`{"limit": 1–50}`, gleicher API-Key-Schutz).
- `deploy/ac-video-retry-release.py` (nur Standardbibliothek): prüft 5-Min-Last
  unter `--max-load` (10), dann Kampagnen-Zählung (`queued`/`rendering` blockieren),
  sonst Freigabe bis `--batch` (6); eine JSON-Zeile je Kampagne, Key nie in Ausgabe;
  `--self-test` ohne Netzzugriffe. Dazu plist-Vorlage (600 s, alles unter
  `~/ac-video-worker`, Log `data/logs/retry-release.log`). Nicht installiert.
- `deploy/ac-video-waechter.py`: `deferred` zählt nicht als wartend (Stillstand
  unverändert); neuer 24-h-Alarm bei zu altem `oldestDeferredAt`, gleicher
  Meldeweg, gleiche Entwarnung/Wiederholung.
- `DEPLOYMENT.md`: Abschnitt mit Env, LaunchAgent-Installation, Rückweg.
- Tests: neu `test/deferred-retry.test.ts` (7 Tests), `test/retry-release.test.ts`
  (Selbsttest + plist-Prüfung), 3 neue Wächter-Tests; bestehende `deepEqual` auf
  Zählungen um `deferred`/`oldestDeferredAt` ergänzt, Release-Route in die
  Auth-Abdeckung aufgenommen.

## Tests

- `DATA_ROOT_DIR=$(node -e ...) npm test`: 135 bestanden, 0 Fehler.
- `npx tsc --noEmit -p .`: sauber.
- `python3 deploy/ac-video-retry-release.py --self-test`: 10 Prüfungen bestanden.

## Bewusste Entscheidungen

- `platformStats().videos` enthält zusätzlich `deferred` (Spec: „Kampagnenstatistik");
  die Pitchlane-kompatible Public-Liste ist unverändert.
- Lease-Ablauf setzt bei Zurückstellung `failureReason='render_failed'`
  (zählt laut Spec als `render_failed`; vorher blieb das Feld unberührt).
- Manuelles `retry` auf `deferred` gibt volle 3 Versuche (wie bei `failed`),
  nicht nur einen — die 1-Versuch-Grenze gilt für die automatische Freigabe.

## Ungeprüft / Restrisiken

- Echter Timer-Lauf gegen laufenden Server und echter LaunchAgent-Start stehen aus
  (nur Fake-API-Selbsttest und plist-Strukturprüfung).
- 24-h-Wächteralarm nur gegen Fake-`ops` geprüft, nicht gegen echten Serverzustand.
- `~/ac-video-worker`-Checkout mit `deploy/`-Skript muss beim Controllerlauf dort
  liegen; Vorlage nimmt Kampagne `geo-fallback-20261105` an.
- Videos, die während `deferred` manuell per `retry` neu eingereiht werden,
  können danach erneut zurückgestellt werden (kein `deferredRetryAt` gesetzt).
