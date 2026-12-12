"""Local Python Polling Telegram Bot for Relic Archive (/check, /chack, /status, check, chack)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import BASE_DIR  # noqa: F401
from scripts.live_status_checker import build_live_status_report

CHECK_TRIGGERS = {"/check", "/chack", "/status", "check", "chack"}


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set.")

    api = f"https://api.telegram.org/bot{token}"
    offset = 0
    print("Relic Archive Telegram Status Bot listening...")

    while True:
        try:
            resp = requests.get(
                f"{api}/getUpdates",
                params={"offset": offset, "timeout": 30},
                timeout=40,
            )
            data = resp.json()
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message") or {}
                text = (msg.get("text") or "").strip().lower()
                chat_id = (msg.get("chat") or {}).get("id")
                if not chat_id:
                    continue
                if text.split()[0] in CHECK_TRIGGERS if text else False:
                    requests.post(
                        f"{api}/sendMessage",
                        json={"chat_id": chat_id, "text": "⏳ Checking all 14 Relic Archive platforms..."},
                        timeout=15,
                    )
                    report = build_live_status_report()
                    requests.post(
                        f"{api}/sendMessage",
                        json={
                            "chat_id": chat_id,
                            "text": report[:4000],
                            "parse_mode": "HTML",
                            "disable_web_page_preview": True,
                        },
                        timeout=20,
                    )
        except Exception as exc:
            print(f"Polling error: {exc}")
            time.sleep(5)


if __name__ == "__main__":
    main()
