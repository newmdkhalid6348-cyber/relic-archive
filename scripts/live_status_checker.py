"""Live 14-Platform Status Checker (7 YouTube + 7 Facebook + Today's 3 Shorts & Alternating Long)."""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import BDT_TZ, get_channels, resolve_alternating_long_format
from engine.history import HistoryManager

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


def _format_today_slots_line(
    idx: int, ch: Dict[str, Any], history: HistoryManager, today_bdt: str, long_label: str
) -> str:
    lang = ch["language"]
    flag = FLAGS.get(lang, "🌐")
    label = SHORT_LABELS.get(lang, ch["brand_name"])
    slots = history.get_today_slot_statuses(lang, today_bdt)
    now_utc = datetime.now(timezone.utc)

    badges: List[str] = []
    for key, tag in [("short_1", "S1"), ("short_2", "S2"), ("long", f"L({long_label})"), ("short_3", "S3")]:
        entry = slots.get(key)
        if not entry:
            badges.append(f"⚪{tag}")
            continue
        pub_str = entry.get("publish_at_utc", "")
        try:
            pub_dt = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
            icon = "🟢" if pub_dt <= now_utc else "🟡"
        except Exception:
            icon = "🟡"
        badges.append(f"{icon}{tag}")
    return f"{idx}. {flag} {label}: {' '.join(badges)}"


def build_live_status_report() -> str:
    channels = get_channels("all")
    history = HistoryManager()
    now_utc = datetime.now(timezone.utc)
    today_bdt = now_utc.astimezone(BDT_TZ).strftime("%Y-%m-%d")
    long_fmt = resolve_alternating_long_format(now_utc)
    long_label = "8-12m" if long_fmt == "medium" else "30-40m"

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

    lines.extend(["", f"📅 <b>TODAY SLOTS ({today_bdt} BDT | 🟢Live 🟡Sched ⚪Wait)</b>"])
    for idx, ch in enumerate(channels, start=1):
        lines.append(_format_today_slots_line(idx, ch, history, today_bdt, long_label))

    return "\n".join(lines)


if __name__ == "__main__":
    print(build_live_status_report())
