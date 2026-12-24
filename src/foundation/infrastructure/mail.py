"""Sending email over SMTP. Without a server, development prints messages to the log."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from email.message import EmailMessage

import structlog

from foundation.config import Settings

log = structlog.get_logger()


class SmtpMailer:
    def __init__(self, settings: Settings):
        self._settings = settings

    async def send(self, to: str, subject: str, text: str) -> None:
        if not self._settings.smtp_host:
            log.info("email_not_sent_no_smtp_server", to=to, subject=subject, text=text)
            return
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = self._settings.mail_from, to, subject
        message.set_content(text)
        await asyncio.to_thread(self._deliver, message)

    def _deliver(self, message: EmailMessage) -> None:
        s, context = self._settings, ssl.create_default_context()
        if s.smtp_port == 465:
            client: smtplib.SMTP = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=20, context=context)
        else:
            client = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20)
        with client:
            if s.smtp_port != 465:
                client.starttls(context=context)
            if s.smtp_user:
                client.login(s.smtp_user, s.smtp_password.get_secret_value())
            client.send_message(message)
