"""Backfill all existing Long videos (>= 180s) into each channel's Master Playlist without duplicates."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import get_channels
from engine.playlists import ensure_master_playlist


def _parse_iso_dur(iso: str) -> int:
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    h, mins, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mins * 60 + s


def _build_yt(refresh_token: str):
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.getenv("YOUTUBE_CLIENT_ID", "").strip(),
        client_secret=os.getenv("YOUTUBE_CLIENT_SECRET", "").strip(),
        scopes=[
            "https://www.googleapis.com/auth/youtube.upload",
            "https://www.googleapis.com/auth/youtube",
            "https://www.googleapis.com/auth/youtube.readonly",
            "https://www.googleapis.com/auth/youtube.force-ssl",
        ],
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _list_playlist_video_ids(yt: Any, playlist_id: str, limit: int = 300) -> List[str]:
    vids: List[str] = []
    page_token = None
    while len(vids) < limit:
        resp = yt.playlistItems().list(
            part="contentDetails",
            playlistId=playlist_id,
            maxResults=50,
            **({"pageToken": page_token} if page_token else {}),
        ).execute()
        for it in resp.get("items") or []:
            vid = (it.get("contentDetails") or {}).get("videoId")
            if vid:
                vids.append(str(vid))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return vids[:limit]


def backfill_channel_playlist(channel: Dict[str, Any]) -> Dict[str, Any]:
    lang = channel["language"]
    rt = os.getenv(channel["youtube_token_env"], "").strip()
    if not rt:
        return {"playlist_id": "", "added": 0, "total_in_playlist": 0}
    yt = _build_yt(rt)
    pl_info = ensure_master_playlist(yt, channel)
    if not pl_info or not pl_info.get("playlist_id"):
        return {"playlist_id": "", "added": 0, "total_in_playlist": 0}
    master_pid = pl_info["playlist_id"]

    existing_in_pl: Set[str] = set(_list_playlist_video_ids(yt, master_pid, limit=500))

    mine = yt.channels().list(part="id,contentDetails", mine=True).execute()
    items = mine.get("items") or []
    uploads_pid = (items[0].get("contentDetails") or {}).get("relatedPlaylists", {}).get("uploads", "") if items else ""
    if not uploads_pid:
        return {"playlist_id": master_pid, "added": 0, "total_in_playlist": len(existing_in_pl)}

    upload_ids = _list_playlist_video_ids(yt, uploads_pid, limit=300)
    long_ids: List[str] = []
    for i in range(0, len(upload_ids), 50):
        batch = upload_ids[i : i + 50]
        v_resp = yt.videos().list(part="contentDetails", id=",".join(batch)).execute()
        for v in v_resp.get("items") or []:
            dur = _parse_iso_dur((v.get("contentDetails") or {}).get("duration", ""))
            if dur >= 180:
                long_ids.append(str(v["id"]))

    # Insert oldest-first among missing long videos so playlist order stays chronological
    added = 0
    for vid in reversed(long_ids):
        if vid in existing_in_pl:
            continue
        try:
            yt.playlistItems().insert(
                part="snippet",
                body={
                    "snippet": {
                        "playlistId": master_pid,
                        "resourceId": {"kind": "youtube#video", "videoId": vid},
                    }
                },
            ).execute()
            existing_in_pl.add(vid)
            added += 1
        except Exception:
            pass

    final_items = _list_playlist_video_ids(yt, master_pid, limit=500)
    return {
        "playlist_id": master_pid,
        "added": added,
        "total_in_playlist": len(final_items),
    }


def main() -> None:
    report: Dict[str, Any] = {}
    for ch in get_channels("all"):
        report[ch["language"]] = backfill_channel_playlist(ch)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
