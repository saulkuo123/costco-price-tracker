from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Sequence

import requests

from .config import NotificationSettings


class Notifier:
    def __init__(self, settings: NotificationSettings):
        self.settings = settings

    def available_channels(self) -> list[str]:
        channels: list[str] = []
        if self.settings.discord_webhook_url:
            channels.append("discord")
        if self.settings.telegram_bot_token and self.settings.telegram_chat_id:
            channels.append("telegram")
        if (
            self.settings.smtp_host
            and self.settings.email_from
            and self.settings.email_to
            and self.settings.smtp_user
            and self.settings.smtp_password
        ):
            channels.append("email")
        return channels

    def notify(self, message: str, channels: Sequence[str] | None = None) -> list[str]:
        selected = set(channels or self.available_channels())
        channels: list[str] = []
        if "discord" in selected and self.settings.discord_webhook_url:
            self._notify_discord(message)
            channels.append("discord")
        if "telegram" in selected and self.settings.telegram_bot_token and self.settings.telegram_chat_id:
            self._notify_telegram(message)
            channels.append("telegram")
        if (
            "email" in selected
            and self.settings.smtp_host
            and self.settings.email_from
            and self.settings.email_to
            and self.settings.smtp_user
            and self.settings.smtp_password
        ):
            self._notify_email(message)
            channels.append("email")
        return channels

    def _notify_discord(self, message: str) -> None:
        resp = requests.post(
            self.settings.discord_webhook_url,
            json={"content": message[:1900]},
            timeout=15,
        )
        resp.raise_for_status()

    def _notify_telegram(self, message: str) -> None:
        token = self.settings.telegram_bot_token
        chat_id = self.settings.telegram_chat_id
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        resp = requests.post(url, json={"chat_id": chat_id, "text": message[:4000]}, timeout=15)
        resp.raise_for_status()

    def _notify_email(self, message: str) -> None:
        msg = EmailMessage()
        msg["Subject"] = "Costco Price Tracker Alert"
        msg["From"] = self.settings.email_from
        msg["To"] = self.settings.email_to
        msg.set_content(message)

        with smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=20) as smtp:
            if self.settings.smtp_use_tls:
                smtp.starttls()
            smtp.login(self.settings.smtp_user, self.settings.smtp_password)
            smtp.send_message(msg)
