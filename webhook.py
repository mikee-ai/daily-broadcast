"""Webhooks for the daily-broadcast service.

GET  /?t=<token>&e=<urlencoded_email>  -> verify HMAC, mark unsubscribed, return HTML.
POST /unsubscribe                       -> RFC 8058 one-click unsubscribe; same logic.
POST /resend-clicks                     -> Resend email.clicked webhook (Svix signed);
                                           adds the recipient to a Resend audience based
                                           on which tracked URL was clicked.
GET  /healthz                           -> 200 OK.

Stdlib only. Listens 127.0.0.1:8770. Reads UNSUB_SECRET, RESEND_API_KEY,
RESEND_WEBHOOK_SECRET from ~/srv/daily-broadcast/.env. Writes to
~/srv/daily-broadcast/db.sqlite.
"""
import base64
import hmac
import hashlib
import json
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "db.sqlite"
ENV_PATH = ROOT / ".env"
LISTEN = ("127.0.0.1", 8770)


def _env_value(key: str) -> str:
    for line in ENV_PATH.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == key:
            return v.strip()
    return ""


def load_secret():
    val = _env_value("UNSUB_SECRET")
    if not val:
        raise RuntimeError("UNSUB_SECRET not in .env")
    return val


SECRET = load_secret().encode()
RESEND_API_KEY = _env_value("RESEND_API_KEY")
RESEND_WEBHOOK_SECRET = _env_value("RESEND_WEBHOOK_SECRET")

# Click → audience mapping. Exact URL match after normalization (lowercase, no trailing /).
PATH_A_AUDIENCE_ID = "96660237-349f-4566-9174-48e9e2c83e99"  # Path A — Learning AI (mikee.ai)
PATH_B_AUDIENCE_ID = "a8ba87f9-511c-4e63-91c1-1f501937812e"  # Path B — Installing AI (aiinstall.co)
WHOP_CHECKOUT_AUDIENCE_ID = "939f06ca-5406-436b-863a-369a8ff4b11f"  # Whop Checkout — plan_LXO9TX4SEVnVp
CLICK_URL_TO_AUDIENCE = {
    "https://mikee.ai": PATH_A_AUDIENCE_ID,
    "https://aiinstall.co": PATH_B_AUDIENCE_ID,
    "https://whop.com/checkout/plan_lxo9tx4sevnvp": WHOP_CHECKOUT_AUDIENCE_ID,
}


def normalize_url(u: str) -> str:
    return (u or "").strip().rstrip("/").lower()


def expected_token(email: str) -> str:
    mac = hmac.new(SECRET, email.lower().strip().encode(), hashlib.sha256).hexdigest()
    return mac[:32]


def mark_unsubscribed(email: str) -> bool:
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.execute(
            "UPDATE subscribers SET unsubscribed_at = COALESCE(unsubscribed_at, CURRENT_TIMESTAMP) "
            "WHERE email = ?",
            (email.lower().strip(),),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def render(ok: bool, email: str) -> bytes:
    if ok:
        body = f"<!doctype html><meta charset=utf-8><title>Unsubscribed</title>" \
               f"<style>body{{font-family:system-ui;max-width:480px;margin:8em auto;padding:0 1em;color:#222}}</style>" \
               f"<h1>You are unsubscribed</h1>" \
               f"<p><strong>{email}</strong> will no longer receive marketing emails from Mikee AI.</p>" \
               f"<p style=color:#666>Transactional messages (booking confirmations, receipts) may still be sent if you start them.</p>"
    else:
        body = f"<!doctype html><meta charset=utf-8><title>Link invalid</title>" \
               f"<style>body{{font-family:system-ui;max-width:480px;margin:8em auto;padding:0 1em;color:#222}}</style>" \
               f"<h1>This unsubscribe link is not valid</h1>" \
               f"<p>If you keep seeing this, reply to any email from us and we will remove you manually.</p>"
    return body.encode()


def verify_svix_signature(secret: str, msg_id: str, msg_ts: str, msg_sig: str, body: bytes) -> bool:
    """Verify a Resend (Svix) webhook signature."""
    if not (secret and msg_id and msg_ts and msg_sig):
        return False
    try:
        ts = int(msg_ts)
    except ValueError:
        return False
    if abs(time.time() - ts) > 300:  # 5-min replay window
        return False
    raw = secret.split("_", 1)[1] if secret.startswith("whsec_") else secret
    try:
        secret_bytes = base64.b64decode(raw)
    except Exception:
        return False
    signed = f"{msg_id}.{msg_ts}.".encode() + body
    expected = base64.b64encode(hmac.new(secret_bytes, signed, hashlib.sha256).digest()).decode()
    for sig in msg_sig.split(" "):
        parts = sig.split(",", 1)
        if len(parts) == 2 and parts[0] == "v1" and hmac.compare_digest(parts[1], expected):
            return True
    return False


def add_contact_to_audience(audience_id: str, email: str) -> tuple[int, str]:
    """POST a contact to a Resend audience. Returns (status, body)."""
    payload = json.dumps({"email": email, "unsubscribed": False}).encode()
    req = urllib.request.Request(
        f"https://api.resend.com/audiences/{audience_id}/contacts",
        data=payload,
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
            "User-Agent": "mikee-resend-click-webhook/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except urllib.error.URLError as e:
        return 0, f"URLError: {e}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _process(self, qs):
        params = urllib.parse.parse_qs(qs)
        token = (params.get("t") or [""])[0]
        email = (params.get("e") or [""])[0]
        if not token or not email or not hmac.compare_digest(token, expected_token(email)):
            return False, email
        ok = mark_unsubscribed(email)
        return True, email if ok else email  # treat unknown email as success (privacy)

    def _handle_resend_click(self):
        msg_id = self.headers.get("svix-id", "")
        msg_ts = self.headers.get("svix-timestamp", "")
        msg_sig = self.headers.get("svix-signature", "")
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""

        if not verify_svix_signature(RESEND_WEBHOOK_SECRET, msg_id, msg_ts, msg_sig, body):
            sys.stderr.write("resend-click: signature rejected\n")
            self.send_response(401); self.end_headers(); self.wfile.write(b"invalid signature"); return

        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception as e:
            sys.stderr.write(f"resend-click: bad json: {e}\n")
            self.send_response(400); self.end_headers(); self.wfile.write(b"invalid json"); return

        event_type = payload.get("type") or payload.get("event") or ""
        if event_type != "email.clicked":
            self.send_response(200); self.end_headers(); self.wfile.write(b"ignored"); return

        data = payload.get("data", {}) or {}
        click = data.get("click") or {}
        url = click.get("link") or click.get("url") or data.get("link") or ""
        audience_id = CLICK_URL_TO_AUDIENCE.get(normalize_url(url))
        if not audience_id:
            self.send_response(200); self.end_headers(); self.wfile.write(b"not a tracked url"); return

        to_field = data.get("to")
        if isinstance(to_field, list) and to_field:
            email = to_field[0]
        elif isinstance(to_field, str):
            email = to_field
        else:
            email = data.get("email", "")

        if not email:
            sys.stderr.write(f"resend-click: no recipient email in payload (url={url})\n")
            self.send_response(200); self.end_headers(); self.wfile.write(b"no email"); return

        status, resp_body = add_contact_to_audience(audience_id, email)
        sys.stderr.write(
            f"resend-click: {email} clicked {url} → audience {audience_id} "
            f"(status={status} body={resp_body[:200]})\n"
        )
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/healthz":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        ok, email = self._process(parsed.query)
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        body = render(ok, email)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/resend-clicks":
            self._handle_resend_click(); return
        if parsed.path != "/unsubscribe":
            self.send_response(404); self.end_headers(); return
        # body may be form-encoded (RFC 8058 List-Unsubscribe-Post) or in query
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        qs = parsed.query or body
        ok, email = self._process(qs)
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok" if ok else b"invalid")


def main():
    httpd = ThreadingHTTPServer(LISTEN, Handler)
    sys.stderr.write(f"webhook listening on {LISTEN[0]}:{LISTEN[1]}\n")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
