"""Daily entry point. Idempotent: safe to run multiple times per day, only sends once.

Migrated 2026-05-21: Resend HTTP API → SES SMTP. Subscriber list lives in
SQLite (db.sqlite); sync() refreshes it from Resend audiences so new signups
flowing through Resend forms still land in the local DB.
"""
import argparse
import datetime as dt
import sqlite3
import sys
import time
from pathlib import Path

import lib
import ses_lib

import migrate_resend  # noqa: E402

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "db.sqlite"

# Throttle between sends. Sandbox is 1/sec; prod default is 14/sec.
# Set SEND_DELAY_SECONDS in .env to override.
DEFAULT_DELAY = 1.1


def compute_day(campaign_start_str, today=None):
    today = today or dt.date.today()
    start = dt.date.fromisoformat(campaign_start_str)
    return (today - start).days + 1  # day 1 fires on campaign_start


def sync_db(env):
    """Pull latest Resend contacts into SQLite (idempotent)."""
    migrate_resend.main()


def sendable_subscribers():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT email, first_name, last_name FROM subscribers "
            "WHERE unsubscribed_at IS NULL AND bounced_at IS NULL AND complained_at IS NULL"
        ).fetchall()
    finally:
        conn.close()
    return rows


def mark_bounced(email):
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute(
            "UPDATE subscribers SET bounced_at = CURRENT_TIMESTAMP WHERE email = ?",
            (email,),
        )
        conn.commit()
    finally:
        conn.close()


def send_test(env, day):
    """Render today's email and send to TEST_RECIPIENT via SES (one shot)."""
    to = env.get("TEST_RECIPIENT")
    if not to:
        sys.exit("set TEST_RECIPIENT in .env for --test")
    ses_lib.check_env(env)
    subject, html, text = lib.render_email(day)
    from_addr = f'{env["FROM_NAME"]} <{env["FROM_EMAIL"]}>'
    msg_id = ses_lib.send_one(
        env, from_addr, to, f"[TEST day {day}] {subject}",
        html, text, reply_to=env.get("REPLY_TO"),
    )
    lib.log(f"TEST sent day {day} → {to}  msgid={msg_id}")


def send_broadcast(env, day):
    """Send today's email to every sendable subscriber via SES SMTP."""
    ses_lib.check_env(env)
    subject, html, text = lib.render_email(day)
    from_addr = f'{env["FROM_NAME"]} <{env["FROM_EMAIL"]}>'
    reply_to = env.get("REPLY_TO")

    rows = sendable_subscribers()
    lib.log(f"day {day} broadcast: {len(rows)} sendable, subject={subject!r}")

    delay = float(env.get("SEND_DELAY_SECONDS") or DEFAULT_DELAY)
    sent = 0
    bounced = 0
    failed = 0

    with ses_lib.SMTPSession(env) as session:
        for r in rows:
            email = r["email"]
            try:
                session.send(from_addr, email, subject, html, text, reply_to=reply_to)
                sent += 1
            except Exception as e:
                # SMTP 5xx (permanent failure) → mark bounced. 4xx and transport errors → retry once.
                err_str = str(e)
                code = None
                if hasattr(e, "smtp_code"):
                    code = e.smtp_code
                if code and 500 <= code < 600:
                    mark_bounced(email)
                    bounced += 1
                    lib.log(f"  BOUNCED {email}: {code} {err_str}")
                    continue
                # retry once after 5s
                try:
                    time.sleep(5)
                    session.send(from_addr, email, subject, html, text, reply_to=reply_to)
                    sent += 1
                except Exception as e2:
                    failed += 1
                    lib.log(f"  FAILED {email}: {e2!r}")
            time.sleep(delay)

    lib.log(f"day {day} broadcast done: sent={sent} bounced={bounced} failed={failed}")
    return sent, bounced, failed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--day", type=int, help="Override computed day (1-28)")
    parser.add_argument("--test", action="store_true", help="Send to TEST_RECIPIENT only (no broadcast)")
    parser.add_argument("--skip-sync", action="store_true", help="Skip Resend→SQLite sync")
    parser.add_argument("--force", action="store_true", help="Send even if already sent today")
    parser.add_argument("--dry", action="store_true", help="Report sendable count and subject, no actual send")
    args = parser.parse_args()

    env = lib.load_env()
    state = lib.load_state()
    if not state.get("campaign_start"):
        sys.exit("no campaign_start in state.json — run setup.py first")

    today = dt.date.today().isoformat()
    day = args.day if args.day else compute_day(state["campaign_start"])

    if not args.test and not args.dry and not args.force:
        if state.get("last_sent_date") == today:
            lib.log(f"already sent today (day {state.get('last_sent_day')}); exit")
            return

    if day < 1:
        lib.log(f"campaign hasn't started yet (day {day}); exit")
        return
    if day > 50:
        lib.log(f"campaign complete (day {day} > 50); exit")
        return

    if not args.skip_sync and not args.dry:
        sync_db(env)

    if args.dry:
        subject, _html, _text = lib.render_email(day)
        rows = sendable_subscribers()
        lib.log(f"DRY day {day}: would send to {len(rows)} subscribers, subject={subject!r}")
        return

    if args.test:
        send_test(env, day)
        return

    send_broadcast(env, day)
    state["last_sent_date"] = today
    state["last_sent_day"] = day
    lib.save_state(state)
    lib.log(f"DONE day {day}/{28}")


if __name__ == "__main__":
    main()
