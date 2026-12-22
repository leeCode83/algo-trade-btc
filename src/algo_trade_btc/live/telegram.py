"""Optional Telegram alerts for the live engine (todo 7.4).

Reads ``TELEGRAM_BOT_TOKEN`` / ``TELEGRAM_CHAT_ID`` from the environment. Without
them the notifier is a no-op. Delivery failures are reported loudly to stdout but
never propagate: an alert channel outage must not kill a trading session.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

from dotenv import load_dotenv

TELEGRAM_API_TIMEOUT_S = 5.0


class TelegramNotifier:
    """Best-effort Telegram sender; a no-op unless both env vars are set."""

    def __init__(self, bot_token: str = "", chat_id: str = "") -> None:
        load_dotenv()
        self._bot_token = bot_token.strip() or os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self._chat_id = chat_id.strip() or os.getenv("TELEGRAM_CHAT_ID", "").strip()
        self.enabled = bool(self._bot_token and self._chat_id)

    def send(self, message: str) -> bool:
        """POST the message; return whether delivery was attempted and accepted."""
        if not self.enabled:
            return False
        payload = urllib.parse.urlencode(
            {"chat_id": self._chat_id, "text": message[:4000]}
        ).encode("utf-8")
        url = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        request = urllib.request.Request(url, data=payload, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=TELEGRAM_API_TIMEOUT_S) as response:
                body = json.loads(response.read().decode("utf-8"))
            if not bool(body.get("ok", False)):
                print(f"Telegram API rejected the message: {body}")
                return False
            return True
        except Exception as exc:  # noqa: BLE001 - alerts must never crash the session
            print(f"Telegram delivery failed ({type(exc).__name__}: {exc}); continuing")
            return False


def build_notifier_from_env() -> TelegramNotifier:
    """Construct the notifier from ``.env``; returns a disabled notifier if unset."""
    return TelegramNotifier()
