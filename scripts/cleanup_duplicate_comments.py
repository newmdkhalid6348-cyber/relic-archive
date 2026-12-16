"""Quota-safe duplicate comment cleanup across all 7 YouTube channels and 7 Facebook pages."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import get_channels

GRAPH_URL = "https://graph.facebook.com/v21.0"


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


def cleanup_youtube_duplicates(channel: Dict[str, Any], max_videos: int = 150) -> Dict[str, int]:
    rt = os.getenv(channel["youtube_token_env"], "").strip()
    if not rt:
        return {"videos_checked": 0, "deleted": 0}
    yt = _build_yt(rt)
    mine = yt.channels().list(part="id,contentDetails", mine=True).execute()
    items = mine.get("items") or []
    if not items:
        return {"videos_checked": 0, "deleted": 0}
    my_channel_id = str(items[0]["id"])
    uploads_pid = (items[0].get("contentDetails") or {}).get("relatedPlaylists", {}).get("uploads", "")
    if not uploads_pid:
        return {"videos_checked": 0, "deleted": 0}

    video_ids: List[str] = []
    page_token = None
    while len(video_ids) < max_videos:
        resp = yt.playlistItems().list(
            part="contentDetails",
            playlistId=uploads_pid,
            maxResults=50,
            **({"pageToken": page_token} if page_token else {}),
        ).execute()
        for it in resp.get("items") or []:
            vid = (it.get("contentDetails") or {}).get("videoId")
            if vid:
                video_ids.append(vid)
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    deleted = 0
    for vid in video_ids[:max_videos]:
        try:
            my_comments: List[Dict[str, str]] = []
            c_page = None
            while True:
                c_resp = yt.commentThreads().list(
                    part="snippet",
                    videoId=vid,
                    maxResults=100,
                    textFormat="plainText",
                    **({"pageToken": c_page} if c_page else {}),
                ).execute()
                for th in c_resp.get("items") or []:
                    top = (th.get("snippet") or {}).get("topLevelComment") or {}
                    snip = top.get("snippet") or {}
                    author_id = (snip.get("authorChannelId") or {}).get("value", "")
                    if author_id == my_channel_id and top.get("id"):
                        my_comments.append(
                            {
                                "id": str(top["id"]),
                                "publishedAt": str(snip.get("publishedAt", "")),
                            }
                        )
                c_page = c_resp.get("nextPageToken")
                if not c_page:
                    break

            if len(my_comments) > 1:
                my_comments.sort(key=lambda c: c["publishedAt"])
                for dup in my_comments[1:]:
                    try:
                        yt.comments().delete(id=dup["id"]).execute()
                        deleted += 1
                    except Exception:
                        pass
        except Exception:
            # Skip videos with comments disabled or private/deleted status
            continue

    return {"videos_checked": len(video_ids[:max_videos]), "deleted": deleted}


def cleanup_facebook_duplicates(channel: Dict[str, Any]) -> Dict[str, int]:
    page_id = os.getenv(channel["fb_page_id_env"], "").strip()
    token = os.getenv(channel["fb_token_env"], "").strip()
    if not (page_id and token):
        return {"objects_checked": 0, "deleted": 0}

    obj_ids: Set[str] = set()
    for edge in ("posts", "videos"):
        try:
            r = requests.get(
                f"{GRAPH_URL}/{page_id}/{edge}",
                params={"fields": "id,created_time", "limit": 50, "access_token": token},
                timeout=30,
            )
            if r.ok:
                for row in (r.json() or {}).get("data") or []:
                    if row.get("id"):
                        obj_ids.add(str(row["id"]))
        except Exception:
            pass

    deleted = 0
    seen_comment_ids: Set[str] = set()
    for oid in sorted(obj_ids):
        try:
            r = requests.get(
                f"{GRAPH_URL}/{oid}/comments",
                params={"fields": "id,from,message,created_time", "limit": 100, "access_token": token},
                timeout=30,
            )
            if not r.ok:
                continue
            my_comments = [
                c
                for c in ((r.json() or {}).get("data") or [])
                if str((c.get("from") or {}).get("id", "")) == str(page_id) and c.get("id")
            ]
            if len(my_comments) > 1:
                my_comments.sort(key=lambda c: str(c.get("created_time", "")))
                for dup in my_comments[1:]:
                    cid = str(dup["id"])
                    if cid in seen_comment_ids:
                        continue
                    seen_comment_ids.add(cid)
                    del_r = requests.delete(
                        f"{GRAPH_URL}/{cid}",
                        params={"access_token": token},
                        timeout=20,
                    )
                    if del_r.ok:
                        deleted += 1
        except Exception:
            continue

    return {"objects_checked": len(obj_ids), "deleted": deleted}


def main() -> None:
    report: Dict[str, Any] = {"youtube": {}, "facebook": {}, "yt_total_deleted": 0, "fb_total_deleted": 0}
    for ch in get_channels("all"):
        lang = ch["language"]
        yt_res = cleanup_youtube_duplicates(ch)
        fb_res = cleanup_facebook_duplicates(ch)
        report["youtube"][lang] = yt_res
        report["facebook"][lang] = fb_res
        report["yt_total_deleted"] += yt_res["deleted"]
        report["fb_total_deleted"] += fb_res["deleted"]
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
