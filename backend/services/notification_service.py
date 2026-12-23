"""Email notification service (gracefully skips SMTP when unconfigured)."""
import logging
import smtplib
from email.message import EmailMessage
from typing import Optional
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database.models import Notification

logger = logging.getLogger(__name__)


def create_notification(
    db: Session,
    title: str,
    message: str,
    notification_type: str = "INFO",
    user_id: Optional[int] = None,
    company_id: Optional[int] = None,
) -> Notification:
    notif = Notification(
        user_id=user_id,
        company_id=company_id,
        title=title[:150],
        message=message,
        notification_type=notification_type,
    )
    db.add(notif)
    db.flush()
    return notif


def send_email(to_email: str, subject: str, body_text: str) -> bool:
    """Send plain-text email if SMTP is configured. Never raises secrets or crashes callers."""
    if not settings.smtp_configured:
        logger.info("SMTP not configured; skipping email to %s (%s)", to_email, subject)
        return False
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = f"{settings.SMTP_FROM_NAME} <{settings.SMTP_USER}>"
        msg["To"] = to_email
        msg.set_content(body_text)

        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15) as server:
            if settings.SMTP_USE_TLS:
                server.starttls()
            server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.send_message(msg)
        return True
    except Exception as exc:
        logger.warning("Email delivery failed (%s)", type(exc).__name__)
        return False
