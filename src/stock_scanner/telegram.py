from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Delivery:
    ok: bool
    detail: str


def send_once(store, sender, identity: str, message: str) -> str:
    """Persisted lease avoids concurrent sends; no false success on lost ownership."""
    owner = store.claim_alert(identity)
    if owner is None:
        return 'already_sent' if store.alert_exists(identity) else 'busy'
    try:
        delivery = sender.send(message)
    except Exception as exc:
        delivery = Delivery(False, type(exc).__name__)  # never leak sender URL/token
    status = 'sent' if delivery.ok else 'failed'
    return status if store.finish_alert(identity, owner, status, delivery.detail) else 'busy'


def send_batch(store, sender, identity: str, pages: list[str]) -> dict:
    """Send only unsent pages of an immutable daily report; stop on first failure."""
    report = store.prepare_alert_batch(identity, pages)
    result = dict(sent=0, already_sent=0, pages=len(report), status='sent')
    for index, message in enumerate(report):
        status = send_once(store, sender, f'{identity}:PAGE:{index+1}', message)
        if status not in ('sent', 'already_sent'):
            result['status'] = status
            return result
        result[status] += 1
    if not result['sent']:
        result['status'] = 'already_sent'
    return result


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
        if not isinstance(payload, dict) or type(payload.get('ok')) is not bool:
            return Delivery(False, 'Invalid Telegram response')
        detail = 'ok' if payload['ok'] else str(payload).replace(self._token, '<redacted>')[:300]
        return Delivery(payload['ok'], detail)
