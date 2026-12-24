from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_env(env_path: str | Path = ".env") -> None:
    path = Path(env_path)
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(slots=True)
class NotificationSettings:
    discord_webhook_url: str | None
    telegram_bot_token: str | None
    telegram_chat_id: str | None
    smtp_host: str | None
    smtp_port: int
    smtp_user: str | None
    smtp_password: str | None
    email_from: str | None
    email_to: str | None
    smtp_use_tls: bool
    alert_cooldown_minutes: int
    summary_cooldown_minutes: int

    @classmethod
    def from_env(cls) -> "NotificationSettings":
        smtp_port = int(os.getenv("SMTP_PORT", "587"))
        smtp_use_tls = os.getenv("SMTP_USE_TLS", "1") not in {"0", "false", "False"}
        alert_cooldown = int(os.getenv("ALERT_COOLDOWN_MINUTES", "360"))
        summary_cooldown = int(os.getenv("SUMMARY_COOLDOWN_MINUTES", "1200"))
        return cls(
            discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL"),
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID"),
            smtp_host=os.getenv("SMTP_HOST"),
            smtp_port=smtp_port,
            smtp_user=os.getenv("SMTP_USER"),
            smtp_password=os.getenv("SMTP_PASSWORD"),
            email_from=os.getenv("EMAIL_FROM"),
            email_to=os.getenv("EMAIL_TO"),
            smtp_use_tls=smtp_use_tls,
            alert_cooldown_minutes=alert_cooldown,
            summary_cooldown_minutes=summary_cooldown,
        )
