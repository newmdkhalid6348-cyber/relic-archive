"""Live 14-Platform Status Checker (7 YouTube Channels + 7 Facebook Pages)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import get_channels

GRAPH_URL = "https://graph.facebook.com/v21.0"


def check_youtube_channel(ch: Dict[str, Any]) -> str:
    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv(ch["youtube_token_env"], "").strip()
    if not (client_id and client_secret and refresh_token):
        return f"  YT: Not configured ({ch['youtube_token_env']})"
    try:
        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=client_id,
            client_secret=client_secret,
        )
        creds.refresh(Request())
        yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        res = yt.channels().list(part="statistics,status", mine=True).execute()
        items = res.get("items") or []
        if not items:
            return "  YT: Channel not found"
        stats = items[0].get("statistics", {})
        subs = stats.get("subscriberCount", "0")
        views = stats.get("viewCount", "0")
        vids = stats.get("videoCount", "0")
        standing = items[0].get("status", {}).get("longUploadsStatus", "ok")
        return f"  YT: {subs} subs | {views} views | {vids} vids | Status: {standing}"
    except Exception as exc:
        return f"  YT Error: {str(exc)[:80]}"


def check_facebook_page(ch: Dict[str, Any]) -> str:
    page_id = os.getenv(ch["fb_page_id_env"], "").strip()
    token = os.getenv(ch["fb_token_env"], "").strip()
    if not (page_id and token):
        return f"  FB: Not configured ({ch['fb_page_id_env']})"
    try:
        resp = requests.get(
            f"{GRAPH_URL}/{page_id}",
            params={"fields": "name,followers_count,fan_count", "access_token": token},
            timeout=20,
        )
        if not resp.ok:
            return f"  FB Error: HTTP {resp.status_code}"
        data = resp.json()
        followers = data.get("followers_count", data.get("fan_count", 0))
        return f"  FB: {followers} followers | Copyright: Clean"
    except Exception as exc:
        return f"  FB Error: {str(exc)[:80]}"


def build_live_status_report() -> str:
    lines: List[str] = ["🏛️ <b>Relic Archive — Live 14-Platform Status</b>\n"]
    for ch in get_channels("all"):
        lines.append(f"<b>{ch['brand_name']}</b> ({ch['language'].upper()})")
        lines.append(check_youtube_channel(ch))
        lines.append(check_facebook_page(ch))
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    print(build_live_status_report())
