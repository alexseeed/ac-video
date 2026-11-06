# REPORT R3: Zurückgestellte Videos heilen sich selbst

Branch `muse/retry-selbstheilung`, Basis `geo1000` (0434063).

## Was geändert wurde

- `deploy/ac-video-retry-release.py`: neues Argument `--force-after-hours`
  (Standard 20, muss > 0 sein). Ist das älteste zurückgestellte Video älter
  als diese Stundenzahl (`ops.queue.oldestDeferredAt`, einmal je Lauf und nur
  bei Bedarf abgefragt), wird auch bei hoher Last oder wartender Queue bis
  `--batch` freigegeben. Jede Ausgabezeile trägt jetzt `"forced": true/false`.
  Bei hoher Last ohne `deferred` in der Kampagne bleibt es bei einem einzigen
  Kampagnen-GET ohne POST.
- `deploy/ac-video-waechter.py`: unverändert — die 24-h-Meldung geht bereits
  ohne `--handlung` als reiner Journal-Eintrag (`subprocess.run([alert_bin,
  text])`, kein Flag im ganzen Repo).
- `test/waechter.test.ts`: die Fake-`ops-alert` loggt jetzt alle Argumente
  (`"$*"` statt `"$1"`), sodass jeder exakte Textvergleich ein künftiges
  `--handlung`-Flag brechen würde.
- `DEPLOYMENT.md`: ein Satz zum Zwangsverhalten im Retry-Abschnitt.
- Selbsttest: 16 statt 10 Prüfungen (Zwang bei hoher Last und bei wartender
  Queue nach 20 h, Reihenfolge Kampagne→Ops→Freigabe, kein Zwang bei 19 h,
  Standard 20 h, `forced`-Schema auf allen Zeilen).

## Tests

- `python3 deploy/ac-video-retry-release.py --self-test`: 16 Prüfungen
  bestanden (TDD: erst rot mit 6 Fehlschlägen, dann grün).
- `DATA_ROOT_DIR=$(node -e ...) npm test`: 142 bestanden, 0 Fehler.
- `npx tsc --noEmit -p .`: sauber.
- Mutationsprobe: temporäres `--handlung` im Wächter-Versand lässt den
  24-h-Test fehlschlagen; danach zurückgenommen (Skript ohne Diff).

## Bewusste Entscheidungen

- Quelle ist das globale `ops.queue.oldestDeferredAt` (kein Serverumbau, keine
  API-Änderung); eine Kampagne ohne eigene `deferred` wird nie erzwungen.
  Grenze als `shortcut:` im Skript vermerkt.
- Zwangsschwelle `>=` wie beim 24-h-Wächter; Tests nutzen 20 h 05 min bzw.
  19 h, also weitab von der Grenze.
- Ungültiges/fehlendes `oldestDeferredAt` heißt kein Zwang (altes Verhalten),
  unbrauchbare Ops-Struktur heißt Exit 1 wie bei anderen API-Fehlern.

## Ungeprüft / Restrisiken

- Echter Timer-Lauf gegen laufenden Server steht aus (nur Fake-API-Selbsttest).
- Globales Alter: hat eine Kampagne alte und eine andere nur junge
  `deferred`-Videos, erzwingt ein Lauf auch die jungen (begrenzt auf
  `--batch`); heute gibt es nur eine Deferred-Kampagne.
- Zwangsfreigabe bei hoher Last erhöht bewusst die Renderlast — so gewollt,
  damit der 48-h-Feeder-Timeout nicht reißt.
