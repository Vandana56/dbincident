"""Notifications. Channels (settings.notify_channels): log (always recorded in-app), slack (webhook), email (SMTP).
Notifications inform people; they never change production systems."""
import json
import logging
import smtplib
import urllib.request
from email.message import EmailMessage

from sqlalchemy import text

from .config import settings
from .db import engine

log = logging.getLogger(__name__)


def _record(iid, level, channel, recipient, subject, body, status, error=None):
    with engine.begin() as c:
        c.execute(text("INSERT INTO notifications(incident_id,level,channel,recipient,subject,body,status,error) "
                       "VALUES(:i,:l,:c,:r,:s,:b,:st,:e)"),
                  {"i": iid, "l": level, "c": channel, "r": recipient, "s": subject, "b": body, "st": status, "e": error})


def compose(inc: dict, level: int, reason: str, risk: dict | None, rca_top: dict | None) -> tuple[str, str]:
    subject = f"[{inc['severity']}] L{level} escalation: #{inc['id']} {inc['title']}"
    lines = [f"Incident #{inc['id']} - {inc['title']}", f"Severity {inc['severity']} | status {inc['status']} | escalation level L{level}",
             f"Why escalated: {reason}"]
    if risk:
        lines.append(f"SLA: {risk.get('state')} ({risk.get('remaining_minutes')} min remaining) | predicted breach probability {risk.get('probability')}")
    if rca_top:
        lines.append(f"Likely cause (confidence {rca_top['confidence']:.0%}): {rca_top['cause']}")
    lines.append(f"Open: {settings.public_base_url}/#/incident/{inc['id']}")
    lines.append("Recommendations only - no automated changes have been made.")
    return subject, "\n".join(lines)


def send(iid: int, level: int, recipients: list[dict], subject: str, body: str):
    channels = {c.strip() for c in settings.notify_channels.split(",") if c.strip()}
    for r in recipients:
        _record(iid, level, "log", r["name"], subject, body, "logged")
    if "slack" in channels and settings.slack_webhook_url:
        try:
            names = ", ".join(r["name"] for r in recipients) or "no recipients configured"
            req = urllib.request.Request(settings.slack_webhook_url, method="POST",
                                         data=json.dumps({"text": f"*{subject}*\nTo: {names}\n{body}"}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).read()
            _record(iid, level, "slack", names, subject, body, "sent")
        except Exception as e:
            log.warning("slack failed: %s", e); _record(iid, level, "slack", None, subject, body, "failed", str(e))
    if "email" in channels and settings.smtp_host:
        for r in recipients:
            if not r.get("email"):
                continue
            try:
                m = EmailMessage(); m["From"], m["To"], m["Subject"] = settings.smtp_from, r["email"], subject
                m.set_content(body)
                with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as s:
                    s.starttls()
                    if settings.smtp_user:
                        s.login(settings.smtp_user, settings.smtp_password)
                    s.send_message(m)
                _record(iid, level, "email", r["email"], subject, body, "sent")
            except Exception as e:
                log.warning("email failed: %s", e); _record(iid, level, "email", r["email"], subject, body, "failed", str(e))
