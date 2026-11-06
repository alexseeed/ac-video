#!/usr/bin/env python3
"""Agentur-DB-Sperre, läuft im Container agency-anreicherung-api.

Aufruf: python3 - '<json-payload>' mit diesem Skript auf stdin.
Payload: {"kind": "email"|"domain", "value": "...", "raw": "..."}.
Nutzt dortiges psycopg + SUPABASE_DB_URL, parametrisierte INSERTs.
"""
import json
import os
import sys

import psycopg


def main():
    try:
        payload = json.loads(sys.argv[1])
        kind, value, raw = payload["kind"], payload["value"], payload["raw"]
    except (IndexError, ValueError, KeyError):
        print("suppress_pg: ungültige Nutzdaten", file=sys.stderr)
        return 1
    if kind not in ("email", "domain") or not value:
        print("suppress_pg: ungültige Nutzdaten", file=sys.stderr)
        return 1
    dsn = os.environ.get("SUPABASE_DB_URL")
    if not dsn:
        print("suppress_pg: SUPABASE_DB_URL fehlt", file=sys.stderr)
        return 1
    try:
        with psycopg.connect(dsn) as con:
            with con.cursor() as cur:
                if kind == "email":
                    cur.execute(
                        "INSERT INTO suppressed_emails(email,email_normalized,source,raw)"
                        " VALUES(%s,lower(%s),'legal_abmahnung_auto',%s)"
                        " ON CONFLICT DO NOTHING",
                        (value, value, raw),
                    )
                else:
                    cur.execute(
                        "INSERT INTO suppressed_domains(normalized_domain,source,raw)"
                        " VALUES(lower(%s),'legal_abmahnung_auto',%s)"
                        " ON CONFLICT DO NOTHING",
                        (value, raw),
                    )
    except Exception as err:
        print(f"suppress_pg: DB-Fehler: {type(err).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
