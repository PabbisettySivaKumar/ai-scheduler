"""Telegram Bot API delivery to the reader's private chat with the bot (D2, D3)."""
from __future__ import annotations

import logging
import os
import time

import httpx

log = logging.getLogger(__name__)


class TelegramError(RuntimeError):
    pass


class TelegramSender:
    name = "telegram"

    def __init__(self, token: str, chat_id: str, client: httpx.Client | None = None,
                 pause: float = 1.0):
        self.token = token
        self.chat_id = chat_id
        self.client = client or httpx.Client(timeout=30)
        self.pause = pause

    @classmethod
    def from_env(cls) -> "TelegramSender":
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        chat_id = os.environ.get("TELEGRAM_CHAT_ID")
        if not token or not chat_id:
            raise TelegramError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set")
        return cls(token, chat_id)

    def _send(self, text: str, attempts: int = 4) -> None:
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        body = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        for attempt in range(attempts):
            try:
                resp = self.client.post(url, json=body)
            except httpx.HTTPError as e:
                if attempt == attempts - 1:
                    raise TelegramError(f"network error: {type(e).__name__}") from None
                time.sleep(3 * (attempt + 1))
                continue
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            if resp.status_code == 200 and data.get("ok"):
                return
            if resp.status_code == 429:
                wait = (data.get("parameters") or {}).get("retry_after", 5)
                time.sleep(min(int(wait) + 1, 60))
                continue
            if resp.status_code >= 500 and attempt < attempts - 1:
                time.sleep(3 * (attempt + 1))
                continue
            # Never log the URL: it contains the bot token.
            raise TelegramError(f"Telegram rejected the message ({resp.status_code}): "
                                f"{data.get('description', resp.text[:200])}")
        raise TelegramError("Telegram send failed after retries")

    def send_digest(self, messages: list[str]) -> None:
        for n, text in enumerate(messages):
            if n:
                time.sleep(self.pause)  # keep order and stay under rate limits
            self._send(text)
        log.info("sent %d Telegram messages", len(messages))

    def send_notice(self, text: str) -> None:
        self._send(text)
