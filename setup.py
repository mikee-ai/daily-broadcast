"""One-time bootstrap: create master audience in Resend, run initial sync, set campaign start."""
import argparse
import datetime as dt
import sys

import lib


def find_or_create_master(env):
    api = env["RESEND_API_KEY"]
    name = env.get("MASTER_AUDIENCE_NAME", "All Subscribers (Daily Broadcast)")

    existing = lib.load_master()
    if existing and existing.get("id"):
        lib.log(f"master audience already configured: {existing['name']} ({existing['id']})")
        return existing

    audiences = lib.list_audiences(api)
    for a in audiences:
        if a["name"] == name:
            lib.log(f"found existing master audience by name: {a['id']}")
            lib.save_master({"id": a["id"], "name": a["name"]})
            return {"id": a["id"], "name": a["name"]}

    created = lib.create_audience(api, name)
    lib.log(f"created master audience: {created['name']} ({created['id']})")
    lib.save_master({"id": created["id"], "name": created["name"]})
    return {"id": created["id"], "name": created["name"]}


def initial_sync(env, master_id):
    """Pull all unique contacts from source audiences, add any missing to master."""
    api = env["RESEND_API_KEY"]
    sources = lib.load_audiences()

    master_contacts = lib.list_contacts(api, master_id)
    master_emails = {c["email"].lower() for c in master_contacts}
    blocklist = {c["email"].lower() for c in master_contacts if c.get("unsubscribed")}
    lib.log(f"master currently has {len(master_emails)} contacts ({len(blocklist)} unsubscribed)")

    to_add = {}  # email -> (first, last)
    for src in sources:
        try:
            contacts = lib.list_contacts(api, src["id"])
        except Exception as e:
            lib.log(f"  WARN: could not read {src['name']}: {e}")
            continue
        active = [c for c in contacts if not c.get("unsubscribed")]
        lib.log(f"  {src['name']}: {len(contacts)} total, {len(active)} active")
        for c in active:
            em = c["email"].lower()
            if em in master_emails or em in blocklist:
                continue
            if em not in to_add:
                to_add[em] = (c.get("first_name", ""), c.get("last_name", ""))

    lib.log(f"adding {len(to_add)} new contacts to master")
    added = 0
    for em, (first, last) in to_add.items():
        try:
            lib.add_contact(api, master_id, em, first, last, unsubscribed=False)
            added += 1
        except Exception as e:
            lib.log(f"  WARN: could not add {em}: {e}")
    lib.log(f"sync complete: {added} added")
    return added


def set_campaign_start(start_date_str):
    state = lib.load_state()
    if state.get("campaign_start"):
        lib.log(f"campaign_start already set: {state['campaign_start']}")
        return state
    state["campaign_start"] = start_date_str
    state["last_sent_date"] = None
    state["last_sent_day"] = 0
    lib.save_state(state)
    lib.log(f"campaign_start set to {start_date_str}")
    return state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", help="Campaign start date YYYY-MM-DD (day 1 fires that day)")
    parser.add_argument("--reset-start", action="store_true", help="Overwrite existing campaign_start")
    args = parser.parse_args()

    env = lib.load_env()
    master = find_or_create_master(env)
    initial_sync(env, master["id"])

    if args.start:
        if args.reset_start:
            state = lib.load_state()
            state["campaign_start"] = args.start
            state["last_sent_date"] = None
            state["last_sent_day"] = 0
            lib.save_state(state)
            lib.log(f"campaign_start RESET to {args.start}")
        else:
            set_campaign_start(args.start)
    else:
        tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
        set_campaign_start(tomorrow)

    state = lib.load_state()
    lib.log(f"DONE. master={master['id']}  campaign_start={state['campaign_start']}")


if __name__ == "__main__":
    main()
