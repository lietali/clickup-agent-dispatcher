#!/usr/bin/env python3
"""db_ro.py — READ-ONLY Postgres query helper for the ask.py channel (Neon).

Backs the `db-ro` wrapper. Lets Dianne answer DB questions with SELECTs, and NOTHING
else. Two independent guards make writes impossible even if the SQL tries:

  1. Connection uses the `hat_readonly` Neon role (GRANTed SELECT only — no
     INSERT/UPDATE/DELETE/DDL exists for it at the database level).
  2. Every statement runs inside a transaction with `SET TRANSACTION READ ONLY`, so
     the server rejects any write attempt regardless of role grants (defense-in-depth).

The connection string comes from clickup-setup/db-readonly.env (gitignored, 0600). It is
read by literal line-parse — NOT shell-sourced — because the URL contains `?`/`&` that
break `source` (silently yielding an empty URL). The secret is never printed.

Usage:  db-ro "SELECT count(*) FROM \"User\";"
Exit:   0 on success (prints rows), non-zero with a message on error / attempted write.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(os.path.dirname(HERE), "db-readonly.env")


def _load_url():
    """Read NEON_RO_URL by literal first-`=` split. Never shell-source (URL has ?/&)."""
    if not os.path.exists(ENV_FILE):
        sys.exit(f"db-ro: {ENV_FILE} missing — founder must create the read-only role "
                 f"and set NEON_RO_URL (see ClickUp 869e823wx).")
    for line in open(ENV_FILE):
        line = line.rstrip("\n")
        if line.startswith("NEON_RO_URL="):
            val = line.split("=", 1)[1].strip()
            if val:
                return val
    sys.exit("db-ro: NEON_RO_URL not set in db-readonly.env (founder prep incomplete).")


def main(argv):
    if len(argv) != 1 or not argv[0].strip():
        sys.exit('db-ro: usage: db-ro "SELECT ..."  (one read-only SQL statement)')
    sql = argv[0]

    try:
        import psycopg
    except ImportError:
        sys.exit("db-ro: psycopg not installed in the venv — run "
                 "`.venv/bin/pip install -r requirements.txt`.")

    url = _load_url()
    try:
        # autocommit off + explicit read-only transaction = server rejects any write.
        with psycopg.connect(url, connect_timeout=15) as conn:
            conn.autocommit = False
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(sql)
                if cur.description is None:
                    print("(statement executed, no rows returned)")
                else:
                    cols = [c.name for c in cur.description]
                    print(" | ".join(cols))
                    print("-" * (len(" | ".join(cols))))
                    rows = cur.fetchmany(200)   # cap output for the ask channel
                    for r in rows:
                        print(" | ".join("" if v is None else str(v) for v in r))
                    if cur.rowcount is not None and cur.rowcount > 200:
                        print(f"... ({cur.rowcount} rows total, showing first 200)")
            conn.rollback()   # never leave a transaction open; read-only anyway
    except psycopg.errors.ReadOnlySqlTransaction:
        sys.exit("db-ro: BLOCKED — write attempted in a read-only transaction (as intended).")
    except psycopg.Error as e:
        # psycopg errors can carry query text; print only the primary message.
        msg = (getattr(e, "diag", None) and e.diag.message_primary) or str(e).splitlines()[0]
        sys.exit(f"db-ro: query error: {msg}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
