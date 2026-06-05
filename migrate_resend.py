"""One-time (or idempotent) migration: Resend audiences -> SQLite subscribers table.

Reads audiences.json and the existing lib.py helpers. INSERT OR IGNORE keyed by
lowercased email. Marks unsubscribed_at = now() where Resend reports the
unsubscribed flag. Safe to re-run; only adds new rows or flips unsubscribe state.
"""
import json
import sqlite3
import sys
from pathlib import Path

import lib

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "db.sqlite"
SCHEMA_PATH = ROOT / "schema.sql"
AUDIENCES_PATH = ROOT / "audiences.json"


def ensure_schema(conn):
    conn.executescript(SCHEMA_PATH.read_text())
    conn.commit()


def main():
    env = lib.load_env()
    api = env["RESEND_API_KEY"]

    sources = json.loads(AUDIENCES_PATH.read_text())["source_audiences"]

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    ensure_schema(conn)

    total_seen = 0
    total_added = 0
    total_unsub = 0

    for src in sources:
        name = src["name"]
        try:
            contacts = lib.list_contacts(api, src["id"])
        except Exception as e:
            print("WARN: could not read " + name + ": " + str(e), file=sys.stderr)
            continue
        for c in contacts:
            total_seen += 1
            email = (c.get("email") or "").lower().strip()
            if not email:
                continue
            first = c.get("first_name") or ""
            last = c.get("last_name") or ""
            unsubscribed = bool(c.get("unsubscribed"))

            cur = conn.execute(
                "INSERT OR IGNORE INTO subscribers (email, first_name, last_name, source, unsubscribed_at) "
                "VALUES (?, ?, ?, ?, CASE WHEN ? = 1 THEN CURRENT_TIMESTAMP ELSE NULL END)",
                (email, first, last, name, 1 if unsubscribed else 0),
            )
            if cur.rowcount > 0:
                total_added += 1
                if unsubscribed:
                    total_unsub += 1
            elif unsubscribed:
                conn.execute(
                    "UPDATE subscribers SET unsubscribed_at = COALESCE(unsubscribed_at, CURRENT_TIMESTAMP) WHERE email = ?",
                    (email,),
                )

        conn.commit()
        print("  " + name + ": scanned")

    total = conn.execute("SELECT COUNT(*) FROM subscribers").fetchone()[0]
    sendable = conn.execute(
        "SELECT COUNT(*) FROM subscribers WHERE unsubscribed_at IS NULL AND bounced_at IS NULL AND complained_at IS NULL"
    ).fetchone()[0]
    unsub = conn.execute("SELECT COUNT(*) FROM subscribers WHERE unsubscribed_at IS NOT NULL").fetchone()[0]

    print()
    print("Resend rows scanned:   " + str(total_seen))
    print("New rows added:        " + str(total_added))
    print("  ...of which unsub:   " + str(total_unsub))
    print("DB total subscribers:  " + str(total))
    print("DB unsubscribed:       " + str(unsub))
    print("DB sendable:           " + str(sendable))


if __name__ == "__main__":
    main()
