#!/usr/bin/env python3
"""Gibt zurueckgestellte ac-video-Videos frei, wenn das Air ruhig ist.

Laeuft als LaunchAgent auf dem Air: Pro Kampagne wird nur freigegeben, wenn
die 5-Minuten-Last unter der Schwelle liegt und nichts mehr wartet (neue
Videos haben Vorrang). Nur Standardbibliothek. Der API-Schluessel wird nie
ausgegeben oder geloggt.
"""
import argparse
import io
import json
import os
import sys
import tempfile
import urllib.request
from contextlib import redirect_stdout
from datetime import datetime, timezone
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


def release_campaign(base_url, api_key, campaign, batch, load):
    """Eine Kampagne pruefen und ggf. freigeben; liefert die Ergebniszeile."""
    now = datetime.now(timezone.utc).isoformat()
    if load is None:
        return {"time": now, "campaign": campaign, "load": None, "released": 0, "remaining": None, "skipped": "high_load"}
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
    if waiting > 0:
        return {"time": now, "campaign": campaign, "load": load, "released": 0,
                "remaining": int(deferred), "skipped": "queue_busy"}
    answer = http_json("POST", base_url, api_key, f"/api/platform/v1/campaigns/{campaign}/deferred/release", {"limit": batch})
    try:
        released, remaining = int(answer["released"]), int(answer["remaining"])
    except (TypeError, KeyError, ValueError):
        raise RuntimeError(f"Freigabeantwort unbrauchbar: {campaign}") from None
    return {"time": now, "campaign": campaign, "load": load, "released": released,
            "remaining": remaining, "skipped": None}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Zurueckgestellte ac-video-Videos bei ruhigem Rechner freigeben.")
    parser.add_argument("--env-file", default=DEFAULT_ENV_FILE)
    parser.add_argument("--campaign", action="append", default=[], help="Kampagnen-ID (mehrfach erlaubt)")
    parser.add_argument("--max-load", type=float, default=10.0)
    parser.add_argument("--batch", type=int, default=6)
    parser.add_argument("--self-test", action="store_true", help="Interne Pruefungen ohne Netzzugriffe")
    args = parser.parse_args(argv)
    if args.self_test:
        return 0 if self_test() else 1
    if not args.campaign:
        print("ac-video-retry-release: mindestens eine Kampagne mit --campaign angeben", file=sys.stderr)
        return 1
    if not 1 <= args.batch <= 50:
        print("ac-video-retry-release: --batch muss zwischen 1 und 50 liegen", file=sys.stderr)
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
    try:
        for campaign in args.campaign:
            print(json.dumps(release_campaign(base_url, api_key, campaign, args.batch, calm), ensure_ascii=False))
    except RuntimeError as error:
        print(f"ac-video-retry-release: {error}", file=sys.stderr)
        return 1
    return 0


def self_test():
    """Pruefungen mit gefaelschter API und Last; keine Netzzugriffe."""
    secret = "retry-release-fixture-schluessel"
    calls = []

    def fake_http(method, base_url, api_key, path, payload=None):
        calls.append((method, path, payload))
        assert api_key == secret, "Schluessel muss durchgereicht werden"
        if method == "GET":
            return {"counts": fake_http.counts}
        assert payload == {"limit": 4}, "Batch muss als Limit gesendet werden"
        return {"released": 2, "remaining": 5}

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
            # Hohe Last: keine einzige Anfrage, aber eine Zeile mit Grund.
            with mock.patch("os.getloadavg", return_value=(99.0, 12.5, 11.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4"])
            line = json.loads(out.getvalue().strip())
            ok &= check("hohe Last meldet Grund", code == 0 and line["skipped"] == "high_load" and line["released"] == 0)
            ok &= check("hohe Last fragt nichts ab", calls == [])
            # Wartende Videos: nur lesen, nichts freigeben.
            calls.clear()
            fake_http.counts = {"queued": 1, "rendering": 0, "deferred": 7}
            with mock.patch("os.getloadavg", return_value=(1.0, 2.0, 1.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4"])
            line = json.loads(out.getvalue().strip())
            ok &= check("wartende Videos blockieren", code == 0 and line["skipped"] == "queue_busy" and line["remaining"] == 7)
            ok &= check("nur ein GET, kein POST", [c[0] for c in calls] == ["GET"])
            # Ruhig und leer: genau ein POST mit dem Batch.
            calls.clear()
            fake_http.counts = {"queued": 0, "rendering": 0, "deferred": 7}
            with mock.patch("os.getloadavg", return_value=(1.0, 2.0, 1.0)):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = main(["--env-file", env_file, "--campaign", "camp-a", "--batch", "4"])
            line = json.loads(out.getvalue().strip())
            ok &= check("Freigabe meldet Zahlen", code == 0 and (line["released"], line["remaining"], line["skipped"]) == (2, 5, None))
            ok &= check("GET dann POST", [c[0] for c in calls] == ["GET", "POST"])
            ok &= check("Schluessel nie in der Ausgabe", secret not in out.getvalue())
            # Unbrauchbare Antwort: Fehlercode.
            def broken(*args, **kwargs):
                raise RuntimeError("FICTIONAL")
            with mock.patch(__name__ + ".http_json", side_effect=broken):
                with mock.patch("os.getloadavg", return_value=(1.0, 2.0, 1.0)):
                    with redirect_stdout(io.StringIO()):
                        code = main(["--env-file", env_file, "--campaign", "camp-a"])
            ok &= check("Fehler liefern Exit 1", code == 1)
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
