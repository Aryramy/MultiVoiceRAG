"""Email. Messages hold one-time links, so they are never logged."""

import asyncio
import smtplib
import uuid
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol

from app.core.config import EmailBackend, Settings


class Mailer(Protocol):
    async def send(self, to: str, subject: str, body: str) -> None: ...


class FileMailer:
    """Laptop only: writes each message to var/outbox instead of sending it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    async def send(self, to: str, subject: str, body: str) -> None:
        def write() -> None:
            self.folder.mkdir(parents=True, exist_ok=True)
            text = f"To: {to}\nSubject: {subject}\n\n{body}\n"
            (self.folder / f"{uuid.uuid4()}.txt").write_text(text, encoding="utf-8")

        await asyncio.to_thread(write)


class SmtpMailer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def send(self, to: str, subject: str, body: str) -> None:
        s = self.settings
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = s.email_from, to, subject
        message.set_content(body)

        def deliver() -> None:
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15) as smtp:
                smtp.starttls()
                if s.smtp_username:
                    smtp.login(s.smtp_username, s.smtp_password.get_secret_value())
                smtp.send_message(message)

        await asyncio.to_thread(deliver)


def build_mailer(settings: Settings) -> Mailer:
    if settings.email_backend is EmailBackend.SMTP:
        return SmtpMailer(settings)
    return FileMailer(settings.data_dir / "outbox")


def bilingual(english: str, arabic: str, link: str) -> str:
    return f"{english}\n{link}\n\n{arabic}\n{link}"
