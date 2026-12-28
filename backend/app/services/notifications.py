"""Content-minimal reviewer & reminder notifications for Slack, Teams, generic webhooks & SMTP.

STRICT SAFETY RULE: Never include raw meeting transcripts, quotes, draft bodies, or secrets.
Only send metadata (event type, project key, issue key, age/status, and login-gated deep link).
"""

from __future__ import annotations

import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any

import httpx

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class NotificationEvent:
    event_type: str  # DRAFT_POSTED | POST_UNCERTAIN | POST_FAILED | DRAFT_APPROVED | PENDING_APPROVAL_REMINDER
    project_key: str
    issue_key: str | None
    draft_id: str
    actor_name: str | None = None
    age_hours: int | None = None


def build_notification_payload(event: NotificationEvent, *, frontend_base_url: str) -> dict[str, Any]:
    """Build strictly content-minimal notification message with login-gated deep link."""
    link = f"{frontend_base_url.rstrip('/')}/drafts/{event.draft_id}"
    issue_label = event.issue_key or "Unmatched ticket"
    headline = f"[{event.project_key}] {event.event_type.replace('_', ' ')}: {issue_label}"
    parts: list[str] = []
    if event.actor_name:
        parts.append(f"Owner/Actor: {event.actor_name}")
    if event.age_hours is not None:
        parts.append(f"Waiting {event.age_hours}h for review")
    parts.append(f"Review inside Talk to Ticket: {link}")
    return {
        "text": f"{headline}\n" + " · ".join(parts),
        "event_type": event.event_type,
        "project_key": event.project_key,
        "issue_key": event.issue_key,
        "draft_id": event.draft_id,
        "url": link,
    }


def _send_smtp_email(settings: Settings, *, to_email: str, subject: str, body_text: str) -> bool:
    if not (settings.smtp_host.strip() and settings.smtp_from_email.strip() and to_email.strip()):
        return False
    # Never send emails to synthetic placeholder domains.
    if to_email.lower().endswith((".local", ".invalid")):
        return False
    msg = EmailMessage()
    msg["From"] = settings.smtp_from_email.strip()
    msg["To"] = to_email.strip()
    msg["Subject"] = subject[:200]
    msg.set_content(body_text)
    try:
        with smtplib.SMTP(settings.smtp_host.strip(), settings.smtp_port, timeout=10.0) as smtp:
            if settings.smtp_use_tls:
                smtp.starttls()
            if settings.smtp_username.strip() and settings.smtp_password:
                smtp.login(settings.smtp_username.strip(), settings.smtp_password)
            smtp.send_message(msg)
        return True
    except (OSError, smtplib.SMTPException):
        logger.warning("smtp_notification_error")
        return False


def send_notification(
    settings: Settings,
    event: NotificationEvent,
    *,
    recipient_email: str | None = None,
    client: httpx.Client | None = None,
) -> list[str]:
    """Dispatch notification to any configured channels. Failures are logged, never raised."""
    targets: list[tuple[str, str]] = []
    if settings.slack_webhook_url.strip():
        targets.append(("slack", settings.slack_webhook_url.strip()))
    if settings.teams_webhook_url.strip():
        targets.append(("teams", settings.teams_webhook_url.strip()))
    if settings.notification_webhook_url.strip():
        targets.append(("webhook", settings.notification_webhook_url.strip()))

    payload = build_notification_payload(event, frontend_base_url=settings.frontend_base_url)
    delivered: list[str] = []

    if targets:
        owns = client is None
        http = client or httpx.Client(timeout=5.0)
        try:
            for channel, url in targets:
                try:
                    body: dict[str, Any] = {"text": payload["text"]} if channel in ("slack", "teams") else payload
                    resp = http.post(url, json=body)
                    if resp.status_code < 400:
                        delivered.append(channel)
                    else:
                        logger.warning("notification_failed", channel=channel, status_code=resp.status_code)
                except httpx.HTTPError:
                    logger.warning("notification_error", channel=channel)
        finally:
            if owns:
                http.close()

    if recipient_email and settings.smtp_host.strip():
        subject = f"[Talk to Ticket] {event.project_key} {event.issue_key or 'Draft'} awaiting review"
        if _send_smtp_email(settings, to_email=recipient_email, subject=subject, body_text=str(payload["text"])):
            delivered.append("email")

    return delivered
