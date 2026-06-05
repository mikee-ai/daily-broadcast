"""Daily entry point. Idempotent: safe to run multiple times per day, only sends once."""
import argparse
import datetime as dt
import sys

import lib


def compute_day(campaign_start_str, today=None):
    today = today or dt.date.today()
    start = dt.date.fromisoformat(campaign_start_str)
    return (today - start).days + 1  # day 1 fires on campaign_start


def sync(env, master_id):
    """Append-only: pull subscribed contacts from sources, add new ones to master, respect blocklist."""
    api = env["RESEND_API_KEY"]
    sources = lib.load_audiences()

    master_contacts = lib.list_contacts(api, master_id)
    master_emails = {c["email"].lower() for c in master_contacts}
    blocklist = {c["email"].lower() for c in master_contacts if c.get("unsubscribed")}

    to_add = {}
    for src in sources:
        try:
            contacts = lib.list_contacts(api, src["id"])
        except Exception as e:
            lib.log(f"  WARN: could not read {src['name']}: {e}")
            continue
        for c in contacts:
            if c.get("unsubscribed"):
                continue
            em = c["email"].lower()
            if em in master_emails or em in blocklist or em in to_add:
                continue
            to_add[em] = (c.get("first_name", ""), c.get("last_name", ""))

    added = 0
    for em, (first, last) in to_add.items():
        try:
            lib.add_contact(api, master_id, em, first, last, unsubscribed=False)
            added += 1
        except Exception as e:
            lib.log(f"  WARN: could not add {em}: {e}")
    return len(master_emails) + added, added


def send_test(env, day):
    """Render today's email and send to TEST_RECIPIENT via /emails (not broadcast)."""
    to = env.get("TEST_RECIPIENT")
    if not to:
        sys.exit("set TEST_RECIPIENT in .env for --test")
    subject, html, text = lib.render_email(day)
    from_addr = f'{env["FROM_NAME"]} <{env["FROM_EMAIL"]}>'
    # strip unsub token for direct send (no Resend Handlebars context)
    html_for_test = html.replace(lib.UNSUB_TOKEN, "https://example.com/unsubscribe")
    resp = lib.send_email(
        env["RESEND_API_KEY"], from_addr, to, f"[TEST day {day}] {subject}",
        html_for_test, text, reply_to=env.get("REPLY_TO"),
    )
    lib.log(f"TEST sent day {day} → {to}  resend_id={resp.get('id')}")


def send_broadcast(env, master_id, day):
    subject, html, text = lib.render_email(day)
    from_addr = f'{env["FROM_NAME"]} <{env["FROM_EMAIL"]}>'
    bc = lib.create_broadcast(
        env["RESEND_API_KEY"], master_id, from_addr, subject, html, text,
        reply_to=env.get("REPLY_TO"),
    )
    bc_id = bc.get("id")
    lib.log(f"created broadcast {bc_id} for day {day}: {subject!r}")
    resp = lib.send_broadcast(env["RESEND_API_KEY"], bc_id)
    lib.log(f"sent broadcast {bc_id}: {resp}")
    return bc_id


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--day", type=int, help="Override computed day (1-28)")
    parser.add_argument("--test", action="store_true", help="Send to TEST_RECIPIENT only (no broadcast)")
    parser.add_argument("--skip-sync", action="store_true", help="Skip contact sync (faster, for testing)")
    parser.add_argument("--force", action="store_true", help="Send even if already sent today")
    args = parser.parse_args()

    env = lib.load_env()
    state = lib.load_state()
    if not state.get("campaign_start"):
        sys.exit("no campaign_start in state.json — run setup.py first")

    today = dt.date.today().isoformat()
    day = args.day if args.day else compute_day(state["campaign_start"])

    if not args.test and not args.force:
        if state.get("last_sent_date") == today:
            lib.log(f"already sent today (day {state.get('last_sent_day')}); exit")
            return

    if day < 1:
        lib.log(f"campaign hasn't started yet (day {day}); exit")
        return
    if day > 50:
        lib.log(f"campaign complete (day {day} > 50); exit")
        return

    master = lib.load_master()
    if not master:
        sys.exit("master_audience.json missing — run setup.py")

    if not args.skip_sync:
        total, added = sync(env, master["id"])
        lib.log(f"sync: master now has {total} contacts ({added} added today)")

    if args.test:
        send_test(env, day)
        return

    send_broadcast(env, master["id"], day)
    state["last_sent_date"] = today
    state["last_sent_day"] = day
    lib.save_state(state)
    lib.log(f"DONE day {day}/{28}")


if __name__ == "__main__":
    main()
