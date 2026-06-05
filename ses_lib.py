"""SES SMTP sender with per-recipient unsubscribe URL signing.

Used in place of Resend for the daily broadcast. Stdlib only.
"""
import hmac
import hashlib
import smtplib
import urllib.parse
from email.message import EmailMessage
from email.utils import make_msgid

import lib  # for UNSUB_TOKEN constant


SES_REQUIRED = [
    "SES_SMTP_HOST", "SES_SMTP_PORT", "SES_SMTP_USERNAME", "SES_SMTP_PASSWORD",
    "UNSUB_SECRET", "UNSUB_BASE_URL",
]


def check_env(env):
    missing = [k for k in SES_REQUIRED if not env.get(k)]
    if missing:
        raise SystemExit(f"missing env vars for SES: {missing}")


def unsub_url(env, email):
    sec = env["UNSUB_SECRET"].encode()
    token = hmac.new(sec, email.lower().strip().encode(), hashlib.sha256).hexdigest()[:32]
    e = urllib.parse.quote(email)
    return f"{env["UNSUB_BASE_URL"]}/?t={token}&e={e}"


def build_message(env, from_addr, to_email, subject, html, text, reply_to=None):
    unsub = unsub_url(env, to_email)
    html2 = html.replace(lib.UNSUB_TOKEN, unsub)
    text2 = text.replace(lib.UNSUB_TOKEN, unsub)
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = to_email
    msg["Subject"] = subject
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Message-ID"] = make_msgid(domain="mikee.ai")
    msg["List-Unsubscribe"] = f"<{unsub}>, <mailto:unsubscribe@mikee.ai>"
    msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(text2)
    msg.add_alternative(html2, subtype="html")
    return msg


def send_one(env, from_addr, to_email, subject, html, text, reply_to=None):
    """Open one SMTP connection, send one message, return Message-ID. Raises on failure."""
    msg = build_message(env, from_addr, to_email, subject, html, text, reply_to)
    host = env["SES_SMTP_HOST"]
    port = int(env["SES_SMTP_PORT"])
    with smtplib.SMTP(host, port, timeout=30) as s:
        s.starttls()
        s.login(env["SES_SMTP_USERNAME"], env["SES_SMTP_PASSWORD"])
        s.send_message(msg)
    return msg["Message-ID"]


class SMTPSession:
    """Reusable SMTP connection for batch sends. Use as a context manager."""
    def __init__(self, env):
        self.env = env
        self.smtp = None

    def __enter__(self):
        check_env(self.env)
        self.smtp = smtplib.SMTP(self.env["SES_SMTP_HOST"], int(self.env["SES_SMTP_PORT"]), timeout=30)
        self.smtp.starttls()
        self.smtp.login(self.env["SES_SMTP_USERNAME"], self.env["SES_SMTP_PASSWORD"])
        return self

    def __exit__(self, *exc):
        try:
            if self.smtp:
                self.smtp.quit()
        except Exception:
            pass
        self.smtp = None

    def send(self, from_addr, to_email, subject, html, text, reply_to=None):
        msg = build_message(self.env, from_addr, to_email, subject, html, text, reply_to)
        self.smtp.send_message(msg)
        return msg["Message-ID"]
