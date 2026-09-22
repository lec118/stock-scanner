from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Delivery:
    ok: bool
    detail: str


class TelegramSender:
    """Send-only Telegram client. No polling/getUpdates code exists here."""

    def __init__(self, token: str, chat_id: str, timeout: float = 15):
        if not token or not chat_id:
            raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required")
        self.endpoint = f"https://api.telegram.org/bot{token}/sendMessage"
        self._token = token
        self.chat_id = chat_id
        self.timeout = timeout

    def send(self, message: str) -> Delivery:
        body = urllib.parse.urlencode({
            "chat_id": self.chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }).encode()
        request = urllib.request.Request(self.endpoint, data=body, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read())
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}".replace(self._token, "<redacted>")
            return Delivery(False, detail[:300])
        return Delivery(bool(payload.get("ok")), "ok" if payload.get("ok") else str(payload)[:300])
