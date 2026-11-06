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
        kind = payload["kind"]
    except (IndexError, ValueError, KeyError, TypeError):
        print("suppress_pg: ungültige Nutzdaten", file=sys.stderr)
        return 1
    dsn = os.environ.get("SUPABASE_DB_URL")
    if not dsn:
        print("suppress_pg: SUPABASE_DB_URL fehlt", file=sys.stderr)
        return 1
    if kind == "list_legal":
        try:
            with psycopg.connect(dsn) as con:
                with con.cursor() as cur:
                    cur.execute("SELECT email FROM suppressed_emails WHERE source LIKE 'legal\\_%%'")
                    mails = [row[0] for row in cur.fetchall()]
                    cur.execute("SELECT normalized_domain FROM suppressed_domains WHERE source LIKE 'legal\\_%%'")
                    domains = [row[0] for row in cur.fetchall()]
        except Exception as err:
            print(f"suppress_pg: DB-Fehler: {type(err).__name__}", file=sys.stderr)
            return 1
        print(json.dumps({"emails": mails, "domains": domains}))
        return 0
    try:
        value, raw = payload["value"], payload["raw"]
    except (ValueError, KeyError, TypeError):
        print("suppress_pg: ungültige Nutzdaten", file=sys.stderr)
        return 1
    if kind not in ("email", "domain") or not value:
        print("suppress_pg: ungültige Nutzdaten", file=sys.stderr)
        return 1
    try:
        with psycopg.connect(dsn) as con:
            with con.cursor() as cur:
                # Supabase-Pooler liefert teils Sitzungen mit default_transaction_read_only=on (06.11.: 13/30)
                cur.execute("SET TRANSACTION READ WRITE")
                if kind == "email":
                    cur.execute(
                        "INSERT INTO suppressed_emails(email,source,raw)"
                        " VALUES(lower(%s),'legal_abmahnung_auto',%s::jsonb)"
                        " ON CONFLICT (email_normalized) DO UPDATE SET"
                        " source='legal_abmahnung_auto',"
                        " raw=suppressed_emails.raw||jsonb_build_object('abmahnung',EXCLUDED.raw),"
                        " updated_at=now()"
                        " WHERE suppressed_emails.source NOT LIKE 'legal\\_%%'"
                        " RETURNING (xmax = 0) AS inserted",
                        (value, raw),
                    )
                else:
                    cur.execute(
                        "INSERT INTO suppressed_domains(normalized_domain,source,raw)"
                        " VALUES(lower(%s),'legal_abmahnung_auto',%s::jsonb)"
                        " ON CONFLICT (normalized_domain) DO UPDATE SET"
                        " source='legal_abmahnung_auto',"
                        " raw=suppressed_domains.raw||jsonb_build_object('abmahnung',EXCLUDED.raw)"
                        " WHERE suppressed_domains.source NOT LIKE 'legal\\_%%'"
                        " RETURNING (xmax = 0) AS inserted",
                        (value, raw),
                    )
                row = cur.fetchone()
    except Exception as err:
        print(f"suppress_pg: DB-Fehler: {type(err).__name__}", file=sys.stderr)
        return 1
    if row is None:
        counts = {"inserted": 0, "upgraded": 0, "unchanged": 1}
    elif row[0]:
        counts = {"inserted": 1, "upgraded": 0, "unchanged": 0}
    else:
        counts = {"inserted": 0, "upgraded": 1, "unchanged": 0}
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
