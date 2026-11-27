#!/usr/bin/env python3
"""Gibt zurueckgestellte ac-video-Videos frei, wenn der Rechner ruhig ist.

Laeuft als Timer auf einem Worker-Rechner: Pro Kampagne wird nur freigegeben,
wenn die 5-Minuten-Last unter der Schwelle liegt und nichts mehr wartet (neue
Videos haben Vorrang). Ist das aelteste zurueckgestellte Video aelter als
--force-after-hours, wird trotzdem freigegeben (forced). Nur
Standardbibliothek. Der API-Schluessel wird nie ausgegeben oder geloggt.
"""
import argparse
import io
import json
import os
import sys
import tempfile
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

DEFAULT_ENV_FILE = os.path.expanduser("~/.config/ac-video/controller.env")


def read_controller_env(env_file):
    """(SERVER_URL, API_KEY) aus der Env-Datei; wirft ohne Werte zu nennen."""
    values = {}
    with open(env_file, "r", encoding="utf-8") as handle:
        for line in handle:
            key, sep, value = line.strip().partition("=")
            if not sep or key.strip() not in ("SERVER_URL", "API_KEY"):
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key.strip()] = value.strip()
    for name in ("SERVER_URL", "API_KEY"):
        if not values.get(name):
            raise ValueError(f"{name} fehlt oder ist leer in {env_file}")
    return values["SERVER_URL"], values["API_KEY"]


def http_json(method, base_url, api_key, path, payload=None):
    """Geparstes JSON der Platform-API; wirft RuntimeError ohne den Schluessel."""
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(base_url.rstrip("/") + path, data=data, method=method,
                                     headers={"X-Api-Key": api_key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as http_response:
            return json.load(http_response)
    except Exception as error:
        raise RuntimeError(f"{method} {path} scheiterte: {type(error).__name__}") from None


def _parse_time(value):
    """ISO-Zeitstempel als Epoch-Sekunden oder None ohne Beleg."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def release_campaign(base_url, api_key, campaign, batch, load, force_after_hours, oldest_deferred):
    """Eine Kampagne pruefen und ggf. freigeben; liefert die Ergebniszeile.

    Ist das aelteste zurueckgestellte Video aelter als force_after_hours,
    wird auch bei hoher Last oder wartender Queue freigegeben (forced).
    Das Alter kommt aus detail["oldestDeferredAt"]; nur ohne den Schluessel
    liefert oldest_deferred als Fallback das globale Alter aus /ops.
    """
    now = datetime.now(timezone.utc).isoformat()
    detail = http_json("GET", base_url, api_key, f"/api/platform/v1/campaigns/{campaign}")
    try:
        counts = detail["counts"]
        waiting = counts["queued"] + counts["rendering"]
        deferred = counts.get("deferred", 0)
        if isinstance(waiting, bool) or not isinstance(waiting, (int, float)):
            raise ValueError("counts")
        if isinstance(deferred, bool) or not isinstance(deferred, (int, float)):
            raise ValueError("counts")
    except (TypeError, KeyError, ValueError):
        raise RuntimeError(f"Kampagnenzaehlung unbrauchbar: {campaign}") from None
    blocked = "high_load" if load is None else "queue_busy" if waiting > 0 else None
    if blocked is not None and deferred > 0:
        oldest = _parse_time(detail["oldestDeferredAt"]) if "oldestDeferredAt" in detail else oldest_deferred()
    else:
        oldest = None
    forced = oldest is not None and datetime.now(timezone.utc).timestamp() - oldest >= force_after_hours * 3600
    if blocked is not None and not forced:
        return {"time": now, "campaign": campaign, "load": load, "released": 0,
                "remaining": int(deferred), "skipped": blocked, "forced": False}
    if blocked is None and deferred == 0:
        return {"time": now, "campaign": campaign, "load": load, "released": 0,
                "remaining": 0, "skipped": None, "forced": False}
    answer = http_json("POST", base_url, api_key, f"/api/platform/v1/campaigns/{campaign}/deferred/release", {"limit": batch})
    try:
        released, remaining = int(answer["released"]), int(answer["remaining"])
    except (TypeError, KeyError, ValueError):
        raise RuntimeError(f"Freigabeantwort unbrauchbar: {campaign}") from None
    return {"time": now, "campaign": campaign, "load": load, "released": released,
            "remaining": remaining, "skipped": None, "forced": forced}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Zurueckgestellte ac-video-Videos bei ruhigem Rechner freigeben.")
    parser.add_argument("--env-file", default=DEFAULT_ENV_FILE)
    parser.add_argument("--campaign", action="append", default=[], help="Kampagnen-ID, kommagetrennt oder mehrfach erlaubt")
    parser.add_argument("--max-load", type=float, default=10.0)
    parser.add_argument("--batch", type=int, default=6)
    parser.add_argument("--force-after-hours", type=float, default=20.0,
                        help="Zurueckgestellte Videos aelter als N Stunden werden auch bei Last/Queue freigegeben")
    parser.add_argument("--self-test", action="store_true", help="Interne Pruefungen ohne Netzzugriffe")
    args = parser.parse_args(argv)
    if args.self_test:
        return 0 if self_test() else 1
    campaigns: list[str] = []
    for entry in args.campaign:
        for part in entry.split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in campaigns:
                campaigns.append(cleaned)
    if not campaigns:
        print("ac-video-retry-release: mindestens eine Kampagne mit --campaign angeben", file=sys.stderr)
        return 1
    if not 1 <= args.batch <= 50:
        print("ac-video-retry-release: --batch muss zwischen 1 und 50 liegen", file=sys.stderr)
        return 1
    if args.force_after_hours <= 0:
        print("ac-video-retry-release: --force-after-hours muss groesser als 0 sein", file=sys.stderr)
        return 1
    try:
        base_url, api_key = read_controller_env(args.env_file)
    except (OSError, ValueError) as error:
        print(f"ac-video-retry-release: {error}", file=sys.stderr)
        return 1
    try:
        load = round(os.getloadavg()[1], 2)
    except OSError:
        print("ac-video-retry-release: Last nicht lesbar", file=sys.stderr)
        return 1
    calm = load if load < args.max_load else None
    ops_cache = {}

    def oldest_deferred():
        """Fallback fuer aeltere Server: globales Alter aus /ops, einmal je Lauf."""
        if "at" not in ops_cache:
            try:
                response = http_json("GET", base_url, api_key, "/api/platform/v1/ops")
                ops_cache["at"] = _parse_time(response["queue"].get("oldestDeferredAt"))
            except (TypeError, KeyError, AttributeError):
                raise RuntimeError("Ops-Antwort unbrauchbar") from None
        return ops_cache["at"]

    failed = False
    for campaign in campaigns:
        try:
            print(json.dumps(release_campaign(base_url, api_key, campaign, args.batch, calm,
                                              args.force_after_hours, oldest_deferred), ensure_ascii=False))
        except RuntimeError as error:
            print(f"ac-video-retry-release: {error}", file=sys.stderr)
            failed = True
    return 1 if failed else 0


def self_test():
    """Pruefungen mit gefaelschter API und Last; keine Netzzugriffe."""
    secret = "retry-release-fixture-schluessel"
    calls = []

    def fake_http(method, base_url, api_key, path, payload=None):
        calls.append((method, path, payload))
        assert api_key == secret, "Schluessel muss durchgereicht werden"
        if method == "GET":
            if path == "/api/platform/v1/ops":
                return {"queue": {"deferred": 7, "oldestDeferredAt": fake_http.oldest}}
            return {"counts": fake_http.counts}
        assert payload == {"limit": 4}, "Batch muss als Limit gesendet werden"
        return {"released": 2, "remaining": 5}
    now = datetime.now(timezone.utc)
    old = (now - timedelta(hours=20, minutes=5)).isoformat()
    young = (now - timedelta(hours=19)).isoformat()

    passed = [0]
    def check(name, condition):
        if not condition:
            print(f"SELBSTTEST FEHLGESCHLAGEN: {name}", file=sys.stderr)
        else:
            passed[0] += 1
        return condition

    ok = True
    with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as handle:
        handle.write(f'OTHER=1\nSERVER_URL="http://127.0.0.1:9/"\nAPI_KEY=\'{secret}\'\n')
        env_file = handle.name
    try:
        with mock.patch(__name__ + ".http_json", side_effect=fake_http):
            # Hohe Last ohne alte Videos: nur lesen, nichts freigeben.
            fake_http.counts = {"queued": 0, "rendering": 0, "deferred": 0}
            with mock.patch("os.getloadavg", return_value=(99.0, 12.5, 11.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4"])
            line = json.loads(out.getvalue().strip())
            ok &= check("hohe Last meldet Grund", code == 0 and line["skipped"] == "high_load" and line["released"] == 0
                        and line.get("forced") is False)
            ok &= check("hohe Last ohne Deferred fragt nur die Kampagne ab",
                        [c[1] for c in calls] == ["/api/platform/v1/campaigns/camp-a"])
            # Wartende Videos: nur lesen, nichts freigeben.
            calls.clear()
            fake_http.counts = {"queued": 1, "rendering": 0, "deferred": 7}
            fake_http.oldest = young
            with mock.patch("os.getloadavg", return_value=(1.0, 2.0, 1.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4"])
            line = json.loads(out.getvalue().strip())
            ok &= check("wartende Videos blockieren", code == 0 and line["skipped"] == "queue_busy" and line["remaining"] == 7
                        and line.get("forced") is False)
            ok &= check("nur GETs, kein POST", [c[0] for c in calls] == ["GET", "GET"])
            # Ruhig und leer: genau ein POST mit dem Batch.
            calls.clear()
            fake_http.counts = {"queued": 0, "rendering": 0, "deferred": 7}
            with mock.patch("os.getloadavg", return_value=(1.0, 2.0, 1.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4"])
            line = json.loads(out.getvalue().strip())
            ok &= check("Freigabe meldet Zahlen", code == 0 and (line["released"], line["remaining"], line["skipped"]) == (2, 5, None)
                        and line.get("forced") is False)
            ok &= check("GET dann POST", [c[0] for c in calls] == ["GET", "POST"])
            ok &= check("Schluessel nie in der Ausgabe", secret not in out.getvalue())
            # Zwang nach 20 h trotz hoher Last: pruefen, dann freigeben.
            calls.clear()
            fake_http.counts = {"queued": 0, "rendering": 0, "deferred": 7}
            fake_http.oldest = old
            with mock.patch("os.getloadavg", return_value=(99.0, 12.5, 11.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4",
                                 "--force-after-hours", "20"])
            line = json.loads(out.getvalue().strip())
            ok &= check("Zwang bei hoher Last nach 20 h",
                        code == 0 and line.get("forced") is True and line["skipped"] is None
                        and (line["released"], line["remaining"]) == (2, 5))
            ok &= check("Zwang fragt Kampagne, Ops, dann Freigabe",
                        [(c[0], c[1]) for c in calls] == [("GET", "/api/platform/v1/campaigns/camp-a"),
                                                          ("GET", "/api/platform/v1/ops"),
                                                          ("POST", "/api/platform/v1/campaigns/camp-a/deferred/release")])
            # Zwang nach 20 h trotz wartender Queue.
            calls.clear()
            fake_http.counts = {"queued": 1, "rendering": 0, "deferred": 7}
            with mock.patch("os.getloadavg", return_value=(1.0, 2.0, 1.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4",
                                 "--force-after-hours", "20"])
            line = json.loads(out.getvalue().strip())
            ok &= check("Zwang bei wartender Queue nach 20 h",
                        code == 0 and line.get("forced") is True and line["released"] == 2)
            # 19 h: Alter pruefen, aber nichts freigeben.
            calls.clear()
            fake_http.counts = {"queued": 0, "rendering": 0, "deferred": 7}
            fake_http.oldest = young
            with mock.patch("os.getloadavg", return_value=(99.0, 12.5, 11.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4",
                                 "--force-after-hours", "20"])
            line = json.loads(out.getvalue().strip())
            ok &= check("kein Zwang bei 19 h",
                        code == 0 and line["skipped"] == "high_load" and line["released"] == 0
                        and line.get("forced") is False)
            ok &= check("19 h fragt Alter ab, ohne POST", [c[0] for c in calls] == ["GET", "GET"])
            # Standard sind 20 Stunden: ohne Flag wird nach 20 h erzwungen.
            calls.clear()
            fake_http.oldest = old
            with mock.patch("os.getloadavg", return_value=(99.0, 12.5, 11.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4"])
            line = json.loads(out.getvalue().strip())
            ok &= check("Standard erzwingt nach 20 h", code == 0 and line.get("forced") is True)
            # Unbrauchbare Antwort: Fehlercode.
            def broken(*args, **kwargs):
                raise RuntimeError("FICTIONAL")
            with mock.patch(__name__ + ".http_json", side_effect=broken):
                with mock.patch("os.getloadavg", return_value=(1.0, 2.0, 1.0)):
                    with redirect_stdout(io.StringIO()):
                        code = main(["--env-file", env_file, "--campaign", "camp-a"])
            ok &= check("Fehler liefern Exit 1", code == 1)
        # Mehrkampagnen: A alt wird erzwungen, B jung bleibt stehen, kein /ops.
        multi_calls: list = []

        def fake_multi(method, base_url, api_key, path, payload=None):
            multi_calls.append((method, path, payload))
            assert api_key == secret, "Schluessel muss durchgereicht werden"
            if path == "/api/platform/v1/ops":
                raise AssertionError("/ops darf bei kampagnenspezifischem Alter nicht abgefragt werden")
            if method == "GET":
                if path.endswith("/camp-a"):
                    return {"counts": {"queued": 0, "rendering": 0, "deferred": 2}, "oldestDeferredAt": old}
                if path.endswith("/camp-b"):
                    return {"counts": {"queued": 0, "rendering": 0, "deferred": 3}, "oldestDeferredAt": young}
                raise AssertionError(f"unerwarteter Pfad {path}")
            assert payload == {"limit": 4}, "Batch muss als Limit gesendet werden"
            return {"released": 2, "remaining": 0}
        with mock.patch(__name__ + ".http_json", side_effect=fake_multi):
            with mock.patch("os.getloadavg", return_value=(99.0, 12.5, 11.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--campaign", "camp-b", "--batch", "4"])
        lines = [json.loads(line) for line in out.getvalue().strip().splitlines()]
        ok &= check("nur altes Deferred wird bei Last erzwungen",
                    code == 0 and len(lines) == 2
                    and lines[0]["campaign"] == "camp-a" and lines[0].get("forced") is True and lines[0]["skipped"] is None
                    and lines[1]["campaign"] == "camp-b" and lines[1]["skipped"] == "high_load" and lines[1].get("forced") is False)
        ok &= check("kampagnenspezifisch fragt kein /ops ab",
                    all(c[1] != "/api/platform/v1/ops" for c in multi_calls)
                    and [(c[0], c[1]) for c in multi_calls] == [("GET", "/api/platform/v1/campaigns/camp-a"),
                                                               ("POST", "/api/platform/v1/campaigns/camp-a/deferred/release"),
                                                               ("GET", "/api/platform/v1/campaigns/camp-b")])
        # Fallback: ohne oldestDeferredAt im Detail wird einmal /ops gefragt.
        fallback_calls: list = []

        def fake_fallback(method, base_url, api_key, path, payload=None):
            fallback_calls.append((method, path, payload))
            assert api_key == secret, "Schluessel muss durchgereicht werden"
            if method == "GET":
                if path == "/api/platform/v1/ops":
                    return {"queue": {"deferred": 5, "oldestDeferredAt": old}}
                return {"counts": {"queued": 0, "rendering": 0, "deferred": 5}}
            return {"released": 1, "remaining": 4}
        with mock.patch(__name__ + ".http_json", side_effect=fake_fallback):
            with mock.patch("os.getloadavg", return_value=(99.0, 12.5, 11.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-old", "--batch", "4"])
        line = json.loads(out.getvalue().strip())
        ok &= check("Fallback auf /ops ohne Detail-Schluessel",
                    code == 0 and line.get("forced") is True
                    and ("GET", "/api/platform/v1/ops") in [(c[0], c[1]) for c in fallback_calls])
        # Kommagetrennt und doppelt: Reihenfolge erhalten, Duplikate einmal.
        dedup_calls: list = []

        def fake_dedup(method, base_url, api_key, path, payload=None):
            dedup_calls.append((method, path, payload))
            assert api_key == secret, "Schluessel muss durchgereicht werden"
            if method == "GET":
                return {"counts": {"queued": 0, "rendering": 0, "deferred": 0}, "oldestDeferredAt": None}
            raise AssertionError("ruhig ohne Deferred darf kein POST absetzen")
        with mock.patch(__name__ + ".http_json", side_effect=fake_dedup):
            with mock.patch("os.getloadavg", return_value=(1.0, 2.0, 1.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a,camp-b", "--campaign", "camp-b",
                                 "--campaign", " camp-a ", "--campaign", "", "--batch", "4"])
        lines = [json.loads(entry) for entry in out.getvalue().strip().splitlines()]
        ok &= check("Komma und Duplikate werden in Reihenfolge dedupliziert",
                    code == 0 and [entry["campaign"] for entry in lines] == ["camp-a", "camp-b"]
                    and [c[1] for c in dedup_calls] == ["/api/platform/v1/campaigns/camp-a",
                                                        "/api/platform/v1/campaigns/camp-b"])
        with redirect_stdout(io.StringIO()):
            with redirect_stderr(io.StringIO()):
                ok &= check("leere Kampagnenliste liefert Exit 1",
                            main(["--env-file", env_file, "--campaign", " , , "]) == 1)
        # Fehler in A blockiert B nicht, Exit 1 bleibt.
        err_calls: list = []

        def fake_err(method, base_url, api_key, path, payload=None):
            err_calls.append((method, path, payload))
            assert api_key == secret, "Schluessel muss durchgereicht werden"
            if path == "/api/platform/v1/campaigns/camp-a":
                raise RuntimeError("FICTIONAL-A")
            if path == "/api/platform/v1/campaigns/camp-b":
                return {"counts": {"queued": 0, "rendering": 0, "deferred": 1}, "oldestDeferredAt": young}
            if method == "POST" and path == "/api/platform/v1/campaigns/camp-b/deferred/release":
                assert payload == {"limit": 4}, "Batch muss als Limit gesendet werden"
                return {"released": 1, "remaining": 0}
            raise AssertionError(f"unerwartet {method} {path}")
        with mock.patch(__name__ + ".http_json", side_effect=fake_err):
            with mock.patch("os.getloadavg", return_value=(1.0, 2.0, 1.0)):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--campaign", "camp-b", "--batch", "4"])
        lines = [json.loads(entry) for entry in out.getvalue().strip().splitlines()] if out.getvalue().strip() else []
        ok &= check("Fehler in A verhindert B nicht, Exit 1",
                    code == 1 and len(lines) == 1 and lines[0]["campaign"] == "camp-b"
                    and lines[0]["released"] == 1 and secret not in out.getvalue() and secret not in err.getvalue())
        # Ruhig ohne Deferred: kein POST.
        quiet_calls: list = []

        def fake_quiet(method, base_url, api_key, path, payload=None):
            quiet_calls.append((method, path, payload))
            assert api_key == secret, "Schluessel muss durchgereicht werden"
            if method == "GET":
                return {"counts": {"queued": 0, "rendering": 0, "deferred": 0}, "oldestDeferredAt": None}
            raise AssertionError("kein POST bei ruhig und deferred==0")
        with mock.patch(__name__ + ".http_json", side_effect=fake_quiet):
            with mock.patch("os.getloadavg", return_value=(1.0, 2.0, 1.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4"])
        line = json.loads(out.getvalue().strip())
        ok &= check("ruhig ohne Deferred setzt kein POST ab",
                    code == 0 and line["released"] == 0 and line["remaining"] == 0
                    and line["skipped"] is None and line.get("forced") is False
                    and [c[0] for c in quiet_calls] == ["GET"])
    finally:
        os.unlink(env_file)
    # Argumentfehler ohne Env-Datei.
    with redirect_stdout(io.StringIO()):
        ok &= check("Batchgrenze gilt", main(["--campaign", "x", "--batch", "99"]) == 1)
        ok &= check("Kampagne ist Pflicht", main([]) == 1)
    if ok:
        print(f"retry-release Selbsttest: {passed[0]} Pruefungen bestanden")
    return ok


if __name__ == "__main__":
    sys.exit(main())
