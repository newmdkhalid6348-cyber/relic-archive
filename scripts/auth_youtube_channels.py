"""Interactive OAuth2 helper to generate Refresh Tokens for all 7 Relic Archive YouTube channels."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import get_channels

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.readonly",
]


def main() -> None:
    client_id = os.getenv("YOUTUBE_CLIENT_ID") or input("YOUTUBE_CLIENT_ID: ").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET") or input("YOUTUBE_CLIENT_SECRET: ").strip()

    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }

    print("\n=== Relic Archive — 7 YouTube Channels OAuth Setup ===\n")
    for ch in get_channels("all"):
        ans = input(
            f"Authorize {ch['brand_name']} ({ch['language']}) -> {ch['youtube_token_env']}? [y/N]: "
        ).strip().lower()
        if ans != "y":
            continue
        flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
        print(f"\n{ch['youtube_token_env']}={creds.refresh_token}\n")


if __name__ == "__main__":
    main()
