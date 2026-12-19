"""Mail transport. The only implementation shipped writes to a local outbox file:
this repository never sends a real email. Swapping in a provider means writing one
class with a `send` method; the credential belongs to the mailer service."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..timeutil import iso


class MailTransport(Protocol):
    def send(self, *, recipient: str, subject: str, body: str) -> dict: ...


@dataclass
class ConsoleTransport:
    outbox: Path

    def send(self, *, recipient: str, subject: str, body: str) -> dict:
        message_id = "console-" + uuid.uuid4().hex
        self.outbox.parent.mkdir(parents=True, exist_ok=True)
        with self.outbox.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "message_id": message_id, "to": recipient, "subject": subject,
                "body": body, "sent_at": iso(), "provider": "console",
            }, sort_keys=True) + "\n")
        return {"provider": "console", "message_id": message_id, "outbox": str(self.outbox)}


@dataclass
class SmtpTransport:
    host: str
    port: int
    sender: str
    username: str = ""
    password: str = ""
    use_tls: bool = True

    def send(self, *, recipient: str, subject: str, body: str) -> dict:
        import smtplib
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["From"] = self.sender
        msg["To"] = recipient
        msg["Subject"] = subject
        msg.set_content(body)

        message_id = "smtp-" + uuid.uuid4().hex
        msg["Message-ID"] = f"<{message_id}@shortlist.local>"

        with smtplib.SMTP(self.host, self.port, timeout=15) as server:
            if self.use_tls:
                server.starttls()
            if self.username:
                server.login(self.username, self.password)
            server.send_message(msg)
        return {"provider": "smtp", "message_id": message_id, "delivered": True}
