"""Vercel serverless function: receives quote requests and contact messages and emails them to you.

Set these in Vercel -> Project -> Settings -> Environment Variables:
  SMTP_USER       your Gmail address (the sender)
  SMTP_PASSWORD   a Gmail App Password (not your normal password)
  NOTIFY_EMAIL    where leads should arrive (optional, defaults to SMTP_USER)
  SMTP_HOST / SMTP_PORT  optional, default smtp.gmail.com / 587
"""
import json
import os
import re
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler

EMAIL_RE = re.compile(r"^[^\s@<>,;]+@[^\s@<>,;]+\.[^\s@<>,;]{2,}$")
PHONE_RE = re.compile(r"^[0-9+()\-\s]{7,20}$")
MAX_BODY = 20_000


def one_line(value, limit):
    """Single-line text: collapses all whitespace, so header injection is impossible."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:limit]


def multi_line(value, limit):
    if not isinstance(value, str):
        return ""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value).strip()[:limit]


def build_message(kind, d):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    line = "=" * 60
    if kind == "quote":
        f = {k: one_line(d.get(k), n) for k, n in (
            ("full_name", 100), ("designation", 100), ("organization", 150), ("city", 100),
            ("email", 150), ("phone", 20), ("solution_type", 120), ("product_interest", 150))}
        f["details"] = multi_line(d.get("details"), 3000)
        if not all([f["full_name"], f["organization"], f["email"], f["phone"], f["solution_type"], f["details"]]):
            return None, "Please fill in all required fields marked with *."
        subject = f"[New Quote Request] {f['solution_type']} - {f['organization']}"
        body = (f"New quotation request ({now})\n{line}\n"
                f"Name:          {f['full_name']}\nDesignation:   {f['designation'] or '-'}\n"
                f"Organization:  {f['organization']}\nCity:          {f['city'] or '-'}\n"
                f"Email:         {f['email']}\nPhone:         {f['phone']}\n"
                f"Solution:      {f['solution_type']}\nProduct:       {f['product_interest'] or '-'}\n\n"
                f"Details:\n{f['details']}\n")
    else:
        f = {k: one_line(d.get(k), n) for k, n in (
            ("name", 100), ("email", 150), ("phone", 20), ("organization", 150), ("subject", 150))}
        f["message"] = multi_line(d.get("message"), 3000)
        if not all([f["name"], f["email"], f["message"]]):
            return None, "Please provide your name, email, and message."
        subject = f"[New Website Inquiry] {f['subject'] or 'General Inquiry'} - {f['name']}"
        body = (f"New contact inquiry ({now})\n{line}\n"
                f"Name:          {f['name']}\nOrganization:  {f['organization'] or '-'}\n"
                f"Email:         {f['email']}\nPhone:         {f['phone'] or '-'}\n"
                f"Subject:       {f['subject'] or '-'}\n\nMessage:\n{f['message']}\n")
    if not EMAIL_RE.match(f["email"]):
        return None, "Please enter a valid email address."
    if f["phone"] and not PHONE_RE.match(f["phone"]):
        return None, "Please enter a valid phone number."
    return (subject, body, f["email"]), None


def send(subject, body, reply_to):
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "").strip()
    to = os.environ.get("NOTIFY_EMAIL", "").strip() or user
    if not (user and password and to):
        raise RuntimeError("SMTP is not configured")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"Global Meditach Website <{user}>"
    msg["To"] = to
    msg["Reply-To"] = reply_to
    msg.set_content(body)
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "587"))
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=12) as s:
            s.login(user, password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=12) as s:
            s.starttls()
            s.login(user, password)
            s.send_message(msg)


class handler(BaseHTTPRequestHandler):
    def _reply(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._reply(405, {"error": "Method not allowed."})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            return self._reply(400, {"error": "Your message is too long or empty. Please shorten it and try again."})
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
            assert isinstance(data, dict)
        except Exception:
            return self._reply(400, {"error": "Invalid request."})
        kind = data.get("kind")
        if kind not in ("quote", "contact"):
            return self._reply(400, {"error": "Invalid request."})
        thanks = ("Thank you! Your quotation request has been received. Our engineering team will reach out shortly."
                  if kind == "quote" else "Your inquiry has been submitted. Our team will get back to you promptly.")
        if data.get("website"):  # honeypot filled in => bot: pretend success, send nothing
            return self._reply(201, {"message": thanks})
        parsed, error = build_message(kind, data)
        if error:
            return self._reply(400, {"error": error})
        try:
            send(*parsed)
        except Exception as exc:
            print("lead email failed:", type(exc).__name__)
            return self._reply(502, {"error": "We could not send your request right now. Please call or WhatsApp us directly."})
        self._reply(201, {"message": thanks})
