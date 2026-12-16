"""The send step sits behind one interface so another channel can be added (D2)."""
from __future__ import annotations

import os
from typing import Protocol


class Sender(Protocol):
    name: str

    def send_digest(self, messages: list[str]) -> None: ...

    def send_notice(self, text: str) -> None: ...

    def send_document(self, path, caption: str = "") -> None: ...


class ConsoleSender:
    name = "console"

    def send_digest(self, messages: list[str]) -> None:
        for n, m in enumerate(messages, 1):
            print(f"----- message {n}/{len(messages)} ({len(m)} chars) -----\n{m}\n")

    def send_notice(self, text: str) -> None:
        print(f"----- notice -----\n{text}")

    def send_document(self, path, caption: str = "") -> None:
        print(f"----- document -----\n{path}\n{caption}")


def get_sender(settings, channel: str | None = None) -> Sender:
    channel = channel or os.environ.get("DIGEST_CHANNEL") or settings.get("delivery.channel", "telegram")
    if channel == "console":
        return ConsoleSender()
    if channel == "telegram":
        from .telegram import TelegramSender
        return TelegramSender.from_env()
    raise ValueError(f"unknown delivery channel {channel!r}")
