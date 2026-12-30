"""Email delivery abstraction supporting SMTP and safe dev console/outbox preview."""

from __future__ import annotations

import json
import logging
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class EmailService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.outbox_dir = self.settings.temp_dir / "outbox"

    def send_email(self, *, to_email: str, subject: str, html_body: str, text_body: str) -> bool:
        if self.settings.email_backend == "smtp" and self.settings.smtp_host:
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = self.settings.smtp_from_email
            msg["To"] = to_email
            msg.set_content(text_body)
            msg.add_alternative(html_body, subtype="html")
            try:
                with smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=10) as server:
                    if self.settings.smtp_use_tls:
                        server.starttls()
                    if self.settings.smtp_user:
                        server.login(self.settings.smtp_user, self.settings.smtp_password)
                    server.send_message(msg)
                return True
            except Exception as exc:
                logger.warning("SMTP delivery failed: %s", exc)
                return False

        # Safe console/outbox mode for local development & testing (never logs raw tokens in prod)
        if self.settings.app_env != "production":
            self.outbox_dir.mkdir(parents=True, exist_ok=True)
            entry = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "to": to_email,
                "subject": subject,
                "text": text_body,
            }
            out_file = self.outbox_dir / "emails.jsonl"
            with out_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
            logger.info("Dev email queued to outbox for %s (%s)", to_email, subject)
        else:
            logger.warning("Email backend is 'console' in production; configure SMTP to send emails.")
        return True

    def send_verification_email(self, to_email: str, full_name: str, token: str) -> bool:
        import html

        verify_url = f"{self.settings.frontend_url}/verify-email?token={token}"
        safe_name = html.escape(full_name)
        safe_url = html.escape(verify_url, quote=True)
        subject = "Verify your DataVision AI account"
        text = f"Hi {full_name},\n\nVerify your email by opening: {verify_url}\n"
        html_body = f"<p>Hi {safe_name},</p><p>Verify your email: <a href='{safe_url}'>{safe_url}</a></p>"
        return self.send_email(to_email=to_email, subject=subject, html_body=html_body, text_body=text)

    def send_password_reset_email(self, to_email: str, full_name: str, token: str) -> bool:
        import html

        reset_url = f"{self.settings.frontend_url}/reset-password?token={token}"
        safe_name = html.escape(full_name)
        safe_url = html.escape(reset_url, quote=True)
        subject = "Reset your DataVision AI password"
        text = f"Hi {full_name},\n\nReset your password by opening: {reset_url}\nThis link expires in 1 hour.\n"
        html_body = f"<p>Hi {safe_name},</p><p>Reset your password: <a href='{safe_url}'>{safe_url}</a></p>"
        return self.send_email(to_email=to_email, subject=subject, html_body=html_body, text_body=text)


email_service = EmailService()
