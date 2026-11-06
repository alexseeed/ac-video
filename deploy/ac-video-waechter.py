#!/usr/bin/env python3
"""Wacht auf dem VPS ueber den ac-video-Worker auf dem Air.

Fragt GET /api/platform/v1/ops ab und meldet ueber ops-alert, wenn Videos
warten, aber keine Bewegung stattfindet, oder wenn der Server nicht antwortet.
Nur Standardbibliothek. Der API-Schluessel wird nie ausgegeben oder geloggt.
"""
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone

MSG_STALLED = ("ac-video steht: {n} Videos warten, seit {m} Minuten keine Bewegung. "
               "Bitte den Worker auf dem Air prüfen.")
MSG_UNREACHABLE = ("ac-video antwortet nicht. Videos können gerade nicht erstellt werden. "
                   "Bitte den Server prüfen.")
MSG_DEFERRED = ("ac-video: {n} Videos warten seit über 24 Stunden auf einen freien Rechner. "
                "Bitte den Freigabe-Timer auf dem Air prüfen.")
MSG_RECOVERED = "ac-video läuft wieder."
MSG_VIEWER_OUTBOX = ("ac-video: {n} Zuschauer-Signal(e) nicht zugestellt "
                     "(Bridge lehnte ab oder war nicht erreichbar). "
                     "Bitte Outbox/View-Bridge prüfen, damit kein Zuschauer verloren geht.")
MSG_VIEWER_BRIDGE = ("View-Bridge: {n} Zuschauer-Ereignis(se) nicht an n8n/Close weitergeleitet ({status}). "
                     "Bitte Warteschlange prüfen und nachliefern.")
DEFAULT_VIEWER_QUEUE_DB = "/var/lib/agency-anreicherung/private/okt30k/viewer-crm-state/october_bridge_state.sqlite3"
REPEAT_SECONDS = 60 * 60
DEFERRED_ALARM_SECONDS = 24 * 60 * 60


def _parse_time(value):
    """ISO-Zeitstempel oder None als Epoch-Sekunden; ValueError bei defektem Wert."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def _waiting_and_idle(response, now):
    """(wartende Videos, Minuten ohne Bewegung oder None); ValueError bei unbrauchbarer Antwort."""
    queue, worker = response["queue"], response["worker"]
    waiting = queue["queued"] + queue["rendering"]
    if isinstance(waiting, bool) or not isinstance(waiting, (int, float)):
        raise ValueError("queue")
    stamps = [_parse_time(worker[name]) for name in ("lastClaimAt", "lastCompleteAt")]
    latest = max([s for s in stamps if s is not None], default=None)
    return waiting, None if latest is None else (now - latest) // 60


def _deferred_overdue(response, now):
    """(zurückgestellte Videos, ältestes über 24 h alt?) oder None ohne Beleg."""
    try:
        queue = response["queue"]
        count = queue.get("deferred", 0)
        oldest = _parse_time(queue.get("oldestDeferredAt"))
    except (TypeError, KeyError, AttributeError, ValueError):
        return None
    if isinstance(count, bool) or not isinstance(count, (int, float)):
        return None
    if oldest is None:
        return int(count), False
    return int(count), now - oldest >= DEFERRED_ALARM_SECONDS


def _counter(value):
    """Ganzzahliger Zähler oder None ohne Beleg."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _outbox_lost(response):
    """rejected+dead aus der Ops-Antwort oder None ohne Beleg."""
    try:
        lost = response["outbox"]["rejected"] + response["outbox"]["dead"]
    except (TypeError, KeyError):
        return None
    if isinstance(lost, bool) or not isinstance(lost, (int, float)):
        return None
    return int(lost)


def decide(response, now, state, threshold_minutes):
    """Reine Entscheidung aus Antwort, Zeit und gespeichertem Zustand.

    response ist None bei gescheitertem Abruf, sonst das geparste Ops-JSON.
    Liefert (Meldung oder None, neuer Zustand).
    """
    if not isinstance(state, dict):
        state = {}
    failures = state.get("failures") if isinstance(state.get("failures"), int) else 0
    active = state.get("active") if state.get("active") in ("stalled", "unreachable", "deferred") else None
    alerted_at = state.get("alertedAt") if isinstance(state.get("alertedAt"), (int, float)) else None
    try:
        waiting, idle = _waiting_and_idle(response, now)
    except (TypeError, KeyError, ValueError):
        waiting, idle = None, None
    deferred = _deferred_overdue(response, now)
    if waiting is None:
        failures += 1
        if failures >= 2 and (active != "unreachable" or alerted_at is None or now - alerted_at >= REPEAT_SECONDS):
            return MSG_UNREACHABLE, {"active": "unreachable", "alertedAt": now, "failures": failures}
        return None, {"active": active, "alertedAt": alerted_at, "failures": failures}
    if waiting > 0 and (idle is None or idle >= threshold_minutes):
        # Ohne jeden Zeitstempel gab es nie Bewegung; gemeldet wird die Schwelle.
        minutes = threshold_minutes if idle is None else idle
        if active != "stalled" or alerted_at is None or now - alerted_at >= REPEAT_SECONDS:
            return MSG_STALLED.format(n=int(waiting), m=minutes), {"active": "stalled", "alertedAt": now, "failures": 0}
        return None, {"active": active, "alertedAt": alerted_at, "failures": 0}
    if deferred is not None and deferred[1]:
        if active != "deferred" or alerted_at is None or now - alerted_at >= REPEAT_SECONDS:
            return MSG_DEFERRED.format(n=deferred[0]), {"active": "deferred", "alertedAt": now, "failures": 0}
        return None, {"active": active, "alertedAt": alerted_at, "failures": 0}
    if active is not None:
        return MSG_RECOVERED, {"active": None, "alertedAt": None, "failures": 0}
    return None, {"active": None, "alertedAt": None, "failures": 0}


def decide_viewer(outbox_lost, bridge, state):
    """Reine Entscheidung über verlorene Zuschauer-Signale.

    outbox_lost ist None ohne Beleg (Server unerreichbar), bridge ist None ohne
    lesbare Bridge-DB. Liefert (Meldungen, neuer Zuschauer-Zustand mit eigenen
    Schlüsseln); Erstlauf und sinkende Stände melden nie.
    """
    if not isinstance(state, dict):
        state = {}
    outbox_lost = _counter(outbox_lost)
    messages, viewer = [], {}
    prev = _counter(state.get("outboxLost"))
    if outbox_lost is None:
        if prev is not None:
            viewer["outboxLost"] = prev
    else:
        viewer["outboxLost"] = outbox_lost
        if prev is not None and outbox_lost > prev:
            messages.append(MSG_VIEWER_OUTBOX.format(n=outbox_lost - prev))
    dead = _counter(bridge.get("dead")) if isinstance(bridge, dict) else None
    halted = _counter(bridge.get("halted")) if isinstance(bridge, dict) else None
    if dead is None or halted is None:
        for key in ("bridgeDead", "bridgeHalted"):
            old = _counter(state.get(key))
            if old is not None:
                viewer[key] = old
        return messages, viewer
    old_dead, old_halted = _counter(state.get("bridgeDead")), _counter(state.get("bridgeHalted"))
    viewer["bridgeDead"], viewer["bridgeHalted"] = dead, halted
    if old_dead is not None and old_halted is not None and dead + halted > old_dead + old_halted:
        risen = ", ".join(name for name, now, old in (("dead", dead, old_dead), ("halted", halted, old_halted)) if now > old)
        messages.append(MSG_VIEWER_BRIDGE.format(n=dead + halted - old_dead - old_halted, status=risen))
    return messages, viewer


def read_api_key(env_file):
    """Erster Wert von API_KEYS aus der Env-Datei; wirft ohne den Schlüssel zu nennen."""
    with open(env_file, "r", encoding="utf-8") as handle:
        for line in handle:
            key, sep, value = line.strip().partition("=")
            if not sep or key.strip() != "API_KEYS":
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            first = value.split(",")[0].strip()
            if first:
                return first
            break
    raise ValueError(f"API_KEYS fehlt oder ist leer in {env_file}")


def fetch_ops(base_url, api_key):
    """Ops-JSON oder None bei jedem Fehler (Netz, Status, JSON)."""
    request = urllib.request.Request(base_url.rstrip("/") + "/api/platform/v1/ops", headers={"X-Api-Key": api_key})
    try:
        with urllib.request.urlopen(request, timeout=20) as http_response:
            return json.load(http_response)
    except Exception:
        return None


def read_bridge_counts(path):
    """{'dead': n, 'halted': n} aus der Bridge-Warteschlange oder None ohne lesbare DB."""
    if not path or not os.path.exists(path):
        return None
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            rows = connection.execute("SELECT status, COUNT(*) FROM bridge_queue WHERE status IN ('dead','halted') GROUP BY status").fetchall()
        finally:
            connection.close()
    except Exception:
        return None
    counts = {"dead": 0, "halted": 0}
    for status, count in rows:
        if status in counts:
            counts[status] = count
    return counts


def load_state(path):
    """Gespeicherter Zustand; fehlende oder kaputte Datei gilt als leer."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(path, state):
    """Atomar über Temporärdatei schreiben."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle)
    os.replace(tmp, path)


def send_alert(alert_bin, text):
    """Versand per ops-alert; wirft bei Misserfolg, damit der Zustand bleibt."""
    try:
        completed = subprocess.run([alert_bin, text])
    except OSError as error:
        raise RuntimeError(f"ops-alert startet nicht ({alert_bin}): {error.strerror or error}") from None
    if completed.returncode != 0:
        raise RuntimeError(f"ops-alert scheiterte mit Code {completed.returncode}")
    print(text)


def main():
    try:
        threshold = int(os.environ.get("AC_VIDEO_WAECHTER_MINUTEN", "15"))
    except ValueError:
        print("ac-video-waechter: AC_VIDEO_WAECHTER_MINUTEN ist keine Zahl", file=sys.stderr)
        return 1
    env_file = os.environ.get("AC_VIDEO_ENV_FILE", "/opt/ac-video/.env")
    base_url = os.environ.get("AC_VIDEO_URL", "https://videos.agentur-consulting.de")
    state_path = os.environ.get("AC_VIDEO_WAECHTER_STATE", "/var/lib/ac-video-waechter/state.json")
    alert_bin = os.environ.get("OPS_ALERT_BIN", "/usr/local/sbin/ops-alert")
    queue_db = os.environ.get("AC_VIDEO_VIEWER_QUEUE_DB", DEFAULT_VIEWER_QUEUE_DB)
    try:
        api_key = read_api_key(env_file)
    except (OSError, ValueError) as error:
        print(f"ac-video-waechter: {error}", file=sys.stderr)
        return 1
    state = load_state(state_path)
    response = fetch_ops(base_url, api_key)
    message, new_state = decide(response, int(time.time()), state, threshold)
    viewer_messages, viewer_state = decide_viewer(_outbox_lost(response), read_bridge_counts(queue_db), state)
    messages = ([message] if message is not None else []) + viewer_messages
    if messages:
        try:
            for text in messages:
                send_alert(alert_bin, text)
        except RuntimeError as error:
            print(f"ac-video-waechter: {error}", file=sys.stderr)
            return 1
    new_state.update(viewer_state)
    try:
        save_state(state_path, new_state)
    except OSError as error:
        print(f"ac-video-waechter: Zustand {state_path} nicht schreibbar: {error.strerror or error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
