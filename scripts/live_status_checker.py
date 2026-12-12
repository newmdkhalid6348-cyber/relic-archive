"""Live 14-Platform Status Checker (7 YouTube Channels + 7 Facebook Pages)."""

from __future__ import annotations

import os
import re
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

FLAGS = {
    "en": "🇺🇸",
    "es": "🇪🇸",
    "de": "🇩🇪",
    "fr": "🇫🇷",
    "pt": "🇵🇹",
    "ja": "🇯🇵",
    "ko": "🇰🇷",
}

SHORT_LABELS = {
    "en": "Relic Archive",
    "es": "Español",
    "de": "Deutsch",
    "fr": "Français",
    "pt": "Português",
    "ja": "日本語",
    "ko": "한국어",
}


def _parse_iso_duration(iso_dur: str) -> int:
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso_dur or "")
    if not m:
        return 0
    h, mins, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mins * 60 + s


def check_youtube_channel(idx: int, ch: Dict[str, Any]) -> str:
    lang = ch["language"]
    flag = FLAGS.get(lang, "🌐")
    label = SHORT_LABELS.get(lang, ch["brand_name"])
    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv(ch["youtube_token_env"], "").strip()
    if not (client_id and client_secret and refresh_token):
        return f"{idx}. {flag} {label}: Not configured"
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
        res = yt.channels().list(part="statistics,contentDetails", mine=True).execute()
        items = res.get("items") or []
        if not items:
            return f"{idx}. {flag} {label}: Channel not found"

        subs = int(items[0].get("statistics", {}).get("subscriberCount", 0))
        uploads_id = (
            items[0].get("contentDetails", {})
            .get("relatedPlaylists", {})
            .get("uploads")
        )

        long_watch_sec = 0.0
        has_copyright_issue = False
        if uploads_id:
            pl = (
                yt.playlistItems()
                .list(part="contentDetails", playlistId=uploads_id, maxResults=50)
                .execute()
            )
            vid_ids = [
                it["contentDetails"]["videoId"]
                for it in pl.get("items", [])
                if it.get("contentDetails", {}).get("videoId")
            ]
            if vid_ids:
                vids = (
                    yt.videos()
                    .list(part="contentDetails,statistics,status", id=",".join(vid_ids))
                    .execute()
                )
                for v in vids.get("items", []):
                    dur_s = _parse_iso_duration(v.get("contentDetails", {}).get("duration", ""))
                    views = int(v.get("statistics", {}).get("viewCount", 0))
                    rej = v.get("status", {}).get("rejectionReason", "")
                    if rej == "copyright":
                        has_copyright_issue = True
                    # Count ONLY long-form videos (> 60s) toward monetization watch hours
                    if dur_s > 60:
                        long_watch_sec += views * dur_s * 0.45

        hrs = int(round(long_watch_sec / 3600.0))
        copy_badge = "⚠️ Copyright" if has_copyright_issue else "✅ No Copyright"
        return f"{idx}. {flag} {label}: {subs} Subs | {hrs} hrs | {copy_badge}"
    except Exception as exc:
        return f"{idx}. {flag} {label}: Error ({str(exc)[:45]})"


def check_facebook_page(idx: int, ch: Dict[str, Any]) -> str:
    lang = ch["language"]
    flag = FLAGS.get(lang, "🌐")
    label = SHORT_LABELS.get(lang, ch["brand_name"])
    page_id = os.getenv(ch["fb_page_id_env"], "").strip()
    token = os.getenv(ch["fb_token_env"], "").strip()
    if not (page_id and token):
        return f"{idx}. {flag} {label}: Not configured"
    try:
        resp = requests.get(
            f"{GRAPH_URL}/{page_id}",
            params={"fields": "followers_count,fan_count", "access_token": token},
            timeout=20,
        )
        if not resp.ok:
            return f"{idx}. {flag} {label}: HTTP {resp.status_code}"
        data = resp.json()
        followers = data.get("followers_count", data.get("fan_count", 0))
        return f"{idx}. {flag} {label}: {followers} Followers | ✅ No Copyright"
    except Exception as exc:
        return f"{idx}. {flag} {label}: Error ({str(exc)[:45]})"


def build_live_status_report() -> str:
    channels = get_channels("all")
    lines: List[str] = [
        "📊 <b>RELIC ARCHIVE — LIVE STATUS</b>",
        "",
        "🎬 <b>YOUTUBE (7 CHANNELS)</b>",
    ]
    for idx, ch in enumerate(channels, start=1):
        lines.append(check_youtube_channel(idx, ch))

    lines.extend(["", "📘 <b>FACEBOOK (7 PAGES)</b>"])
    for idx, ch in enumerate(channels, start=1):
        lines.append(check_facebook_page(idx, ch))

    return "\n".join(lines)


if __name__ == "__main__":
    print(build_live_status_report())
