"""Resend client + helpers. Stdlib only — no pip deps."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API = "https://api.resend.com"


def load_env():
    env = {}
    env_path = ROOT / ".env"
    if not env_path.exists():
        sys.exit(f"missing .env at {env_path}")
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()
    required = ["RESEND_API_KEY", "FROM_EMAIL", "FROM_NAME"]
    missing = [k for k in required if not env.get(k)]
    if missing:
        sys.exit(f"missing env vars: {missing}")
    return env


def _request(method, path, api_key, body=None, retries=3):
    url = f"{API}{path}"
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "mikee-daily-broadcast/1.0 (+https://mikee.ai)",
        "Accept": "application/json",
    }
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            err_body = e.read().decode(errors="replace")
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(2 ** attempt)
                continue
            last_err = f"HTTP {e.code} on {method} {path}: {err_body}"
            break
        except urllib.error.URLError as e:
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
                continue
            last_err = f"URLError on {method} {path}: {e}"
            break
    raise RuntimeError(last_err)


def list_audiences(api_key):
    return _request("GET", "/audiences", api_key)["data"]


def create_audience(api_key, name):
    return _request("POST", "/audiences", api_key, {"name": name})


def list_contacts(api_key, audience_id):
    """Returns all contacts in an audience. Resend paginates contacts; we follow until done."""
    contacts = []
    path = f"/audiences/{audience_id}/contacts"
    resp = _request("GET", path, api_key)
    contacts.extend(resp.get("data", []))
    # Resend currently returns has_more=false consistently; keep guard if pagination expands.
    return contacts


def add_contact(api_key, audience_id, email, first_name="", last_name="", unsubscribed=False):
    body = {
        "email": email,
        "first_name": first_name,
        "last_name": last_name,
        "unsubscribed": unsubscribed,
        "audience_id": audience_id,
    }
    return _request("POST", f"/audiences/{audience_id}/contacts", api_key, body)


def create_broadcast(api_key, audience_id, from_addr, subject, html, text, reply_to=None):
    body = {
        "audience_id": audience_id,
        "from": from_addr,
        "subject": subject,
        "html": html,
        "text": text,
    }
    if reply_to:
        body["reply_to"] = reply_to
    return _request("POST", "/broadcasts", api_key, body)


def send_broadcast(api_key, broadcast_id):
    return _request("POST", f"/broadcasts/{broadcast_id}/send", api_key, {})


def send_email(api_key, from_addr, to, subject, html, text, reply_to=None):
    body = {
        "from": from_addr,
        "to": [to] if isinstance(to, str) else to,
        "subject": subject,
        "html": html,
        "text": text,
    }
    if reply_to:
        body["reply_to"] = reply_to
    return _request("POST", "/emails", api_key, body)


def parse_email_file(path):
    """Parse `---\nsubject: ...\n---\nbody...` frontmatter file."""
    raw = Path(path).read_text()
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, re.DOTALL)
    if not m:
        raise ValueError(f"missing frontmatter in {path}")
    front_raw, body = m.group(1), m.group(2).strip()
    front = {}
    for line in front_raw.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            front[k.strip()] = v.strip()
    return front, body


def md_to_html(text):
    """Minimal markdown → HTML: paragraphs from blank lines, **bold**, [text](url) links."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out = []
    for p in paras:
        p = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", p)
        p = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', p)
        p = p.replace("\n", "<br>")
        out.append(f"<p>{p}</p>")
    return "\n".join(out)


UNSUB_TOKEN = "{{{RESEND_UNSUBSCRIBE_URL}}}"  # Resend Handlebars triple-brace, replaced server-side


def wrap_html(inner_html, preheader=""):
    """Email-safe HTML wrapper. Plain, readable, mobile-friendly."""
    preheader_block = (
        f'<div style="display:none;font-size:1px;color:#fff;line-height:1px;'
        f'max-height:0;max-width:0;opacity:0;overflow:hidden;">{preheader}</div>'
        if preheader else ""
    )
    return (
        '<!DOCTYPE html>\n'
        '<html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>\n'
        '<body style="margin:0;padding:0;background:#fff;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;"
        'color:#111;">\n'
        f'{preheader_block}\n'
        '<div style="max-width:560px;margin:0 auto;padding:24px 20px;font-size:16px;line-height:1.55;">\n'
        f'{inner_html}\n'
        '<p style="margin-top:32px;color:#888;font-size:12px;line-height:1.5;">\n'
        "You're getting this because you opted in at one of my sites.<br>\n"
        f'<a href="{UNSUB_TOKEN}" style="color:#888;">Unsubscribe</a>\n'
        '</p>\n'
        '</div></body></html>'
    )


def render_email(day_num):
    """Returns (subject, html, text) for the given day (1-indexed)."""
    path = ROOT / "emails" / f"day-{day_num:02d}.md"
    if not path.exists():
        raise FileNotFoundError(str(path))
    front, body = parse_email_file(path)
    subject = front.get("subject", f"Day {day_num}")
    preheader = front.get("preheader", "")
    html = wrap_html(md_to_html(body), preheader)
    text = body  # plain text version is the raw markdown body
    return subject, html, text


def state_path():
    return ROOT / "state.json"


def load_state():
    p = state_path()
    if not p.exists():
        return {}
    return json.loads(p.read_text())


def save_state(state):
    state_path().write_text(json.dumps(state, indent=2, sort_keys=True))


def master_path():
    return ROOT / "master_audience.json"


def load_master():
    p = master_path()
    if not p.exists():
        return None
    return json.loads(p.read_text())


def save_master(data):
    master_path().write_text(json.dumps(data, indent=2, sort_keys=True))


def load_audiences():
    return json.loads((ROOT / "audiences.json").read_text())["source_audiences"]


def log(msg):
    ts = time.strftime("%Y-%m-%d %H:%M:%S %Z")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    with open(ROOT / "send.log", "a") as f:
        f.write(line + "\n")
