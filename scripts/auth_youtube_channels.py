"""Interactive OAuth2 helper to generate Refresh Tokens for all 7 Relic Archive YouTube channels."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

import requests
from google_auth_oauthlib.flow import InstalledAppFlow

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import BASE_DIR, get_channels
from engine.publisher import Publisher

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]


def _upsert_env(key: str, value: str) -> None:
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    text = env_path.read_text(encoding="utf-8")
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
    if pattern.search(text):
        text = pattern.sub(f"{key}={value}", text, count=1)
    else:
        text = text.rstrip("\n") + f"\n{key}={value}\n"
    env_path.write_text(text, encoding="utf-8")


def _verify_force_ssl_scope(access_token: str) -> bool:
    if not access_token:
        return False
    try:
        ti = requests.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"access_token": access_token},
            timeout=15,
        ).json()
        scopes = str(ti.get("scope", ""))
        return "youtube.force-ssl" in scopes
    except Exception:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Authorize Relic Archive YouTube channels")
    parser.add_argument("--all", action="store_true", help="Authorize all 7 channels sequentially without [y/N] prompt")
    parser.add_argument("--langs", default="", help="Comma-separated language codes to authorize (e.g. en,es)")
    parser.add_argument("--skip-metadata", action="store_true", help="Skip brandingSettings update")
    args = parser.parse_args()

    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip() or input("YOUTUBE_CLIENT_ID: ").strip()
    client_secret = (
        os.getenv("YOUTUBE_CLIENT_SECRET", "").strip() or input("YOUTUBE_CLIENT_SECRET: ").strip()
    )
    _upsert_env("YOUTUBE_CLIENT_ID", client_id)
    _upsert_env("YOUTUBE_CLIENT_SECRET", client_secret)
    os.environ["YOUTUBE_CLIENT_ID"] = client_id
    os.environ["YOUTUBE_CLIENT_SECRET"] = client_secret

    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }

    target_langs = {x.strip().lower() for x in args.langs.split(",") if x.strip()} if args.langs else set()
    channels = [c for c in get_channels("all") if not target_langs or c["language"] in target_langs]

    pub = Publisher()
    print("\n=== Relic Archive — YouTube Channels OAuth Setup (with youtube.force-ssl) ===\n", flush=True)
    for idx, ch in enumerate(channels, start=1):
        if not args.all:
            ans = input(
                f"Authorize {ch['brand_name']} ({ch['language']}) -> {ch['youtube_token_env']}? [y/N]: "
            ).strip().lower()
            if ans != "y":
                continue
        print(
            f"[{idx}/{len(channels)}] Opening browser for: {ch['brand_name']} ({ch['language'].upper()}) -> {ch['youtube_token_env']}",
            flush=True,
        )
        flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
        rt = creds.refresh_token or ""
        has_force_ssl = _verify_force_ssl_scope(creds.token or "")
        print(
            f"  -> Captured {ch['youtube_token_env']} | force-ssl={has_force_ssl}",
            flush=True,
        )
        if rt:
            _upsert_env(ch["youtube_token_env"], rt)
            os.environ[ch["youtube_token_env"]] = rt
            if not args.skip_metadata:
                try:
                    res = pub.configure_youtube_channel_metadata(ch)
                    print(f"Channel metadata update ({ch['language']}): {res}\n", flush=True)
                except Exception as exc:
                    print(f"Metadata update skipped ({ch['language']}): {exc}\n", flush=True)


if __name__ == "__main__":
    main()
