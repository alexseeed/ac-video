#!/usr/bin/env python3
"""Video-Subdomains je DFY-Kunde (D1 Teil A). Nur Standardbibliothek.

Die Liste video-domains.json neben diesem Skript enthaelt je Kunde einen
Eintrag: {"host": "video.getmailfly.de", "redirect": "https://<kunden-website>",
"kunde": "Mailfly"}. Leer ausgeliefert, die echten Werte traegt der Betrieb ein.

render --out <datei> schreibt daraus eine Traefik-Datei fuer /root/traefik-dynamic
(File-Provider): je Host einen websecure-Router auf ac-video@docker (Name aus den
Labels in compose.hostinger.yml) mit tls.certresolver=mytlschallenge, einen
web-Router mit Weiterleitung auf https und einen Router hoeherer Prioritaet fuer
Host(...) && Path(`/`) mit redirectRegex auf die Kunden-Website (302).

check <host> prueft DNS, TLS, Root-Weiterleitung, /healthz und optional mit
--video <shortId> die Landingpage und das GIF. Ausgabe als JSON auf stdout,
Exit 0 nur wenn alles gruen ist.

Testnaehte (nur fuer test/video-domains.test.ts, nie im Betrieb setzen):
VIDEO_DOMAINS_FAKE_DNS: "1.2.3.4" oder "1.2.3.4,5.6.7.8" oder "ERROR:<detail>".
VIDEO_DOMAINS_FAKE_TLS: '{"ok": true, "daysLeft": 30}' oder '{"ok": false, ...}'.
VIDEO_DOMAINS_FAKE_HTTP: Basis-URL eines lokalen HTTP-Servers statt https://host.
"""
import argparse
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import urllib.parse
from datetime import datetime, timezone

SERVICE = "ac-video@docker"
CERT_RESOLVER = "mytlschallenge"
DEFAULT_EXPECT_IP = "72.61.94.203"
TIMEOUT = 10
TLS_MIN_DAYS = 7
ROOT_PRIORITY = 1000

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_FQDN = re.compile(rf"{_LABEL}(?:\.{_LABEL})+\Z")


def valid_host(host):
    """Nur Kleinbuchstaben-FQDN mit mindestens einem Punkt, keine Wildcards."""
    return isinstance(host, str) and len(host) <= 253 and _FQDN.match(host) is not None


def valid_redirect(url):
    """Nur https:// mit Host, ohne Leer- oder Steuerzeichen."""
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return (parts.scheme == "https" and bool(parts.hostname)
            and not any(char.isspace() or ord(char) < 33 or ord(char) == 127 for char in url))


def load_entries(path):
    """Streng gepruefte Liste; ValueError bei jedem Fehler."""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise ValueError("keine Liste")
    entries, seen = [], set()
    for index, item in enumerate(data):
        where = f"Eintrag {index}"
        if not isinstance(item, dict):
            raise ValueError(f"{where}: kein Objekt")
        host, redirect, kunde = item.get("host"), item.get("redirect"), item.get("kunde")
        if not valid_host(host):
            raise ValueError(f"{where}: ungueltiger host {host!r}")
        if not valid_redirect(redirect):
            raise ValueError(f"{where}: ungueltige Weiterleitung {redirect!r}")
        if not isinstance(kunde, str) or not kunde.strip():
            raise ValueError(f"{where}: ungueltiger kunde {kunde!r}")
        if host in seen:
            raise ValueError(f"{where}: doppelter host {host!r}")
        seen.add(host)
        # Optional: alle Pfade dauerhaft auf einen neuen Host umziehen (z. B. Domain auf einer Sperrliste), Root bleibt beim Kunden.
        pfade_nach = item.get("pfade_nach")
        if pfade_nach is not None:
            parts = urllib.parse.urlsplit(pfade_nach) if isinstance(pfade_nach, str) else None
            if not (valid_redirect(pfade_nach) and parts.path in ("", "/") and not parts.query and not parts.fragment):
                raise ValueError(f"{where}: ungueltiges pfade_nach {pfade_nach!r}")
            pfade_nach = pfade_nach.rstrip("/")
        entries.append({"host": host, "redirect": redirect, "kunde": kunde, "pfade_nach": pfade_nach})
    return entries


def _yaml_str(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_yaml(entries):
    """Traefik-Datei als Text; Router- und Middleware-Namen aus dem Host-Slug."""
    lines = ["# Erzeugt von deploy/video-domains.py, nicht von Hand aendern.", "http:"]
    if not entries:
        return "\n".join(lines + ["  routers: {}", "  middlewares: {}"]) + "\n"
    lines.append("  routers:")
    for entry in entries:
        slug = entry["host"].replace(".", "-")
        lines += [
            f"    {slug}-secure:",
            f"      rule: {_yaml_str('Host(`' + entry['host'] + '`)')}",
            '      entryPoints: ["websecure"]',
            *([f'      middlewares: ["{slug}-to-acv"]'] if entry["pfade_nach"] else []),
            f"      service: {SERVICE}",
            "      tls:",
            f"        certResolver: {CERT_RESOLVER}",
            f"    {slug}-http:",
            f"      rule: {_yaml_str('Host(`' + entry['host'] + '`)')}",
            '      entryPoints: ["web"]',
            f'      middlewares: ["{slug}-https"]',
            f"      service: {SERVICE}",
            f"    {slug}-root:",
            f"      rule: {_yaml_str('Host(`' + entry['host'] + '`) && Path(`/`)')}",
            '      entryPoints: ["websecure"]',
            f"      priority: {ROOT_PRIORITY}",
            f'      middlewares: ["{slug}-root-redirect"]',
            f"      service: {SERVICE}",
            "      tls:",
            f"        certResolver: {CERT_RESOLVER}",
        ]
    lines.append("  middlewares:")
    for entry in entries:
        slug = entry["host"].replace(".", "-")
        lines += [
            f"    {slug}-https:",
            "      redirectScheme:",
            "        scheme: https",
            "        permanent: false",
            *([f"    {slug}-to-acv:",
               "      redirectRegex:",
               f"        regex: {_yaml_str('^https?://' + entry['host'].replace('.', chr(92) + '.') + '/(.*)')}",
               f"        replacement: {_yaml_str(entry['pfade_nach'] + '/${1}')}",
               "        permanent: true"] if entry["pfade_nach"] else []),
            f"    {slug}-root-redirect:",
            "      redirectRegex:",
            '        regex: ".*"',
            f"        replacement: {_yaml_str(entry['redirect'])}",
            "        permanent: false",
        ]
    return "\n".join(lines) + "\n"


def render_command(list_path, out_path):
    try:
        text = render_yaml(load_entries(list_path))
    except (OSError, ValueError) as error:
        print(f"video-domains render: {list_path}: {error}", file=sys.stderr)
        return 1
    parent = os.path.dirname(os.path.abspath(out_path))
    try:
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".video-domains-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(tmp, out_path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as error:
        print(f"video-domains render: {out_path}: {error.strerror or error}", file=sys.stderr)
        return 1
    return 0


def resolve_a(host):
    """A-Eintraege ohne Duplikate; OSError bei DNS-Fehler."""
    fake = os.environ.get("VIDEO_DOMAINS_FAKE_DNS")
    if fake is not None:
        if fake.startswith("ERROR:"):
            raise OSError(fake[len("ERROR:"):] or "DNS-Fehler")
        return [part for part in fake.split(",") if part]
    found = []
    for info in socket.getaddrinfo(host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM):
        if info[4][0] not in found:
            found.append(info[4][0])
    return found


def check_dns(host, expect_ip):
    try:
        records = resolve_a(host)
    except OSError as error:
        return {"ok": False, "records": [], "detail": f"DNS-Fehler: {error}"}
    ok = set(records) == {expect_ip}
    return {"ok": ok, "records": records,
            "detail": f"A={','.join(records) or '-'}, erwartet {expect_ip}"}


def tls_days_left(host):
    """(Tage Restlaufzeit, Detail); wirft bei Handshake- oder Prueffehler."""
    fake = os.environ.get("VIDEO_DOMAINS_FAKE_TLS")
    if fake is not None:
        data = json.loads(fake)
        if not data.get("ok"):
            raise ssl.SSLCertVerificationError(data.get("detail") or "TLS-Fehler")
        return float(data.get("daysLeft", 0)), "Testnaht"
    context = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=TIMEOUT) as raw:
        with context.wrap_socket(raw, server_hostname=host) as tls:
            cert = tls.getpeercert()
    if not cert or "notAfter" not in cert:
        raise ssl.SSLCertVerificationError("kein Zertifikat")
    expiry = datetime.strptime(cert["notAfter"].removesuffix(" GMT"), "%b %d %H:%M:%S %Y")
    left = (expiry.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).total_seconds() / 86400
    return left, f"laeuft ab {cert['notAfter']}"


def check_tls(host):
    try:
        days, detail = tls_days_left(host)
    except (OSError, ValueError, ssl.SSLError) as error:
        return {"ok": False, "detail": f"TLS-Fehler: {error}"}
    days_left = int(days)
    ok = days > TLS_MIN_DAYS
    return {"ok": ok, "daysLeft": days_left,
            "detail": f"{days_left} Tage Restlaufzeit ({detail}), mindestens {TLS_MIN_DAYS} noetig"}


def http_get(host, target):
    """(Status, Header klein geschrieben); folgt keinen Weiterleitungen."""
    fake_base = os.environ.get("VIDEO_DOMAINS_FAKE_HTTP")
    if fake_base:
        parts = urllib.parse.urlsplit(fake_base)
        connection = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=TIMEOUT)
        headers = {"Host": host, "Connection": "close"}
    else:
        connection = http.client.HTTPSConnection(host, 443, context=ssl.create_default_context(), timeout=TIMEOUT)
        headers = {"Connection": "close"}
    try:
        connection.request("GET", target, headers=headers)
        response = connection.getresponse()
        return response.status, {name.lower(): value for name, value in response.getheaders()}
    finally:
        connection.close()


def check_root(host, redirect):
    try:
        status, headers = http_get(host, "/")
    except (OSError, ssl.SSLError, http.client.HTTPException) as error:
        return {"ok": False, "detail": f"GET / fehlgeschlagen: {error}"}
    location = headers.get("location", "")
    ok = status == 302 and location == redirect
    return {"ok": ok, "status": status, "location": location,
            "detail": f"GET / -> {status} Location {location!r}, erwartet 302 {redirect!r}"}


def check_health(host):
    try:
        status, _headers = http_get(host, "/healthz")
    except (OSError, ssl.SSLError, http.client.HTTPException) as error:
        return {"ok": False, "detail": f"GET /healthz fehlgeschlagen: {error}"}
    return {"ok": status == 200, "status": status, "detail": f"GET /healthz -> {status}, erwartet 200"}


def check_video(host, short_id):
    try:
        page_status, _headers = http_get(host, f"/video/{short_id}")
        gif_status, gif_headers = http_get(host, f"/thumbnail/{short_id}.gif")
    except (OSError, ssl.SSLError, http.client.HTTPException) as error:
        return {"ok": False, "detail": f"Videoabruf fehlgeschlagen: {error}"}
    content_type = gif_headers.get("content-type", "").split(";")[0].strip().lower()
    page = {"status": page_status, "ok": page_status == 200}
    gif = {"status": gif_status, "contentType": content_type, "ok": gif_status == 200 and content_type == "image/gif"}
    ok = page["ok"] and gif["ok"]
    return {"ok": ok, "page": page, "gif": gif,
            "detail": f"GET /video -> {page_status}, GET /thumbnail -> {gif_status} {content_type!r}"}


def check_command(host, list_path, expect_ip, short_id):
    if not valid_host(host):
        print(f"video-domains check: ungueltiger host {host!r}", file=sys.stderr)
        return 2
    try:
        ipaddress.IPv4Address(expect_ip)
    except ipaddress.AddressValueError:
        print(f"video-domains check: ungueltige IP {expect_ip!r}", file=sys.stderr)
        return 2
    try:
        entries = load_entries(list_path)
    except (OSError, ValueError) as error:
        print(f"video-domains check: {list_path}: {error}", file=sys.stderr)
        return 2
    matches = [entry for entry in entries if entry["host"] == host]
    if not matches:
        print(f"video-domains check: {host} steht nicht in {list_path}", file=sys.stderr)
        return 2
    report = {"host": host, "expectIp": expect_ip,
              "dns": check_dns(host, expect_ip), "tls": check_tls(host),
              "root": check_root(host, matches[0]["redirect"]), "health": check_health(host)}
    if short_id is not None:
        report["video"] = check_video(host, short_id)
    report["ok"] = all(part["ok"] for name, part in report.items() if name not in ("host", "expectIp", "ok"))
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


def main(argv=None):
    default_list = os.path.join(os.path.dirname(os.path.abspath(__file__)), "video-domains.json")
    parser = argparse.ArgumentParser(prog="video-domains.py", description="Video-Subdomains je DFY-Kunde (D1).")
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render", help="Traefik-Datei aus der Hostliste schreiben.")
    render.add_argument("--in", dest="list_path", default=default_list, help="Hostliste (Standard: video-domains.json daneben).")
    render.add_argument("--out", required=True, help="Zieldatei, wird atomar geschrieben.")
    check = sub.add_parser("check", help="DNS, TLS, Root, Health und optional Video pruefen.")
    check.add_argument("host", help="Video-Subdomain aus der Hostliste.")
    check.add_argument("--in", dest="list_path", default=default_list, help="Hostliste (Standard: video-domains.json daneben).")
    check.add_argument("--expect-ip", default=DEFAULT_EXPECT_IP, help=f"Erwartete A-IP (Standard: {DEFAULT_EXPECT_IP}).")
    check.add_argument("--video", metavar="shortId", default=None, help="Zusaetzlich /video/<id> und /thumbnail/<id>.gif pruefen.")
    args = parser.parse_args(argv)
    if args.command == "render":
        return render_command(args.list_path, args.out)
    return check_command(args.host, args.list_path, args.expect_ip, args.video)


if __name__ == "__main__":
    sys.exit(main())
