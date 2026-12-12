"""14-Platform Publisher: YouTube Data API v3 + Facebook Graph API v21.0."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from engine.config import get_target_platform

GRAPH_VERSION = "v21.0"
GRAPH_URL = f"https://graph.facebook.com/{GRAPH_VERSION}"
GRAPH_VIDEO_URL = f"https://graph-video.facebook.com/{GRAPH_VERSION}"


class Publisher:
    def __init__(self) -> None:
        self.yt_client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
        self.yt_client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
        self.fb_stagger_sec = int(os.getenv("FB_STAGGER_DELAY_SEC", "300"))
        self._fb_uploads_done = 0

    def _build_youtube_service(self, refresh_token: str):
        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=self.yt_client_id,
            client_secret=self.yt_client_secret,
            scopes=[
                "https://www.googleapis.com/auth/youtube.upload",
                "https://www.googleapis.com/auth/youtube",
                "https://www.googleapis.com/auth/youtube.readonly",
            ],
        )
        creds.refresh(Request())
        return build("youtube", "v3", credentials=creds, cache_discovery=False)

    def publish_youtube(
        self,
        channel: Dict[str, Any],
        video_path: Path,
        thumbnail_path: Optional[Path],
        title: str,
        description: str,
        tags: list[str],
        publish_at_utc: datetime,
        format_type: str,
    ) -> Dict[str, Any]:
        refresh_token = os.getenv(channel["youtube_token_env"], "").strip()
        if not refresh_token or not self.yt_client_id or not self.yt_client_secret:
            return {"status": "skipped", "reason": "Missing YouTube credentials"}

        youtube = self._build_youtube_service(refresh_token)
        if format_type == "short" and "#shorts" not in title.lower():
            yt_title = f"{title[:88]} #Shorts"
        else:
            yt_title = title[:98]

        body = {
            "snippet": {
                "title": yt_title,
                "description": description,
                "tags": tags[:15],
                "categoryId": "27",  # Education / Documentary
                "defaultLanguage": channel["youtube_language"],
                "defaultAudioLanguage": channel["youtube_language"],
            },
            "status": {
                "privacyStatus": "private",
                "publishAt": publish_at_utc.astimezone(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                "selfDeclaredMadeForKids": False,
            },
        }

        media = MediaFileUpload(
            str(video_path), chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4"
        )
        req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            _, response = req.next_chunk()

        video_id = response["id"]
        if thumbnail_path and thumbnail_path.exists() and format_type != "short":
            try:
                youtube.thumbnails().set(
                    videoId=video_id,
                    media_body=MediaFileUpload(str(thumbnail_path), mimetype="image/jpeg"),
                ).execute()
            except Exception:
                pass

        yt_url = (
            f"https://www.youtube.com/shorts/{video_id}"
            if format_type == "short"
            else f"https://www.youtube.com/watch?v={video_id}"
        )
        return {
            "status": "scheduled",
            "video_id": video_id,
            "url": yt_url,
            "publish_at": body["status"]["publishAt"],
        }

    def configure_youtube_channel_metadata(self, channel: Dict[str, Any]) -> Dict[str, Any]:
        """Set target country, description, and channel keywords via YouTube Data API v3."""
        refresh_token = os.getenv(channel["youtube_token_env"], "").strip()
        if not refresh_token:
            return {"status": "skipped", "reason": "Missing refresh token"}
        youtube = self._build_youtube_service(refresh_token)
        mine = youtube.channels().list(part="id,brandingSettings,status", mine=True).execute()
        items = mine.get("items") or []
        if not items:
            return {"status": "error", "reason": "No channel found"}
        ch_id = items[0]["id"]
        branding = items[0].get("brandingSettings", {})
        ch_cfg = branding.setdefault("channel", {})
        ch_cfg["description"] = channel["channel_description"]
        ch_cfg["keywords"] = " ".join(f'"{kw}"' for kw in channel["youtube_keywords"])
        ch_cfg["country"] = channel["target_country"]
        ch_cfg["defaultLanguage"] = channel["youtube_language"]

        youtube.channels().update(
            part="brandingSettings",
            body={"id": ch_id, "brandingSettings": branding},
        ).execute()

        # YouTube Data API v3 requires brandingSettings and status in separate update calls
        try:
            youtube.channels().update(
                part="status",
                body={"id": ch_id, "status": {"selfDeclaredMadeForKids": False}},
            ).execute()
        except Exception:
            pass

        return {
            "status": "updated",
            "channel_id": ch_id,
            "country": channel["target_country"],
            "language": channel["youtube_language"],
        }

    def _ensure_fb_schedule_ts(self, publish_at_utc: datetime) -> int:
        now = datetime.now(timezone.utc)
        min_allowed = now + timedelta(minutes=16)
        target = publish_at_utc if publish_at_utc >= min_allowed else (now + timedelta(minutes=20))
        return int(target.timestamp())

    def publish_facebook(
        self,
        channel: Dict[str, Any],
        video_path: Path,
        title: str,
        description: str,
        publish_at_utc: datetime,
        format_type: str,
    ) -> Dict[str, Any]:
        page_id = os.getenv(channel["fb_page_id_env"], "").strip()
        page_token = os.getenv(channel["fb_token_env"], "").strip()
        if not page_id or not page_token:
            return {"status": "skipped", "reason": "Missing Facebook Page ID or Token"}

        # 5-minute staggered delay between Facebook page uploads
        if self._fb_uploads_done > 0 and self.fb_stagger_sec > 0:
            time.sleep(self.fb_stagger_sec)

        sched_ts = self._ensure_fb_schedule_ts(publish_at_utc)
        if format_type == "short":
            result = self._publish_fb_reel(
                page_id, page_token, video_path, f"{title}\n\n{description}", sched_ts
            )
        else:
            result = self._publish_fb_resumable_video(
                page_id, page_token, video_path, title, description, sched_ts
            )
        self._fb_uploads_done += 1
        return result

    def _publish_fb_reel(
        self,
        page_id: str,
        token: str,
        video_path: Path,
        description: str,
        sched_ts: int,
    ) -> Dict[str, Any]:
        start_resp = requests.post(
            f"{GRAPH_URL}/{page_id}/video_reels",
            data={"upload_phase": "start", "access_token": token},
            timeout=30,
        )
        start_resp.raise_for_status()
        start_data = start_resp.json()
        video_id = start_data["video_id"]
        upload_url = start_data["upload_url"]

        file_size = video_path.stat().st_size
        with video_path.open("rb") as f:
            up_resp = requests.post(
                upload_url,
                headers={
                    "Authorization": f"OAuth {token}",
                    "offset": "0",
                    "file_size": str(file_size),
                },
                data=f,
                timeout=300,
            )
        up_resp.raise_for_status()

        fin_resp = requests.post(
            f"{GRAPH_URL}/{page_id}/video_reels",
            data={
                "upload_phase": "finish",
                "video_id": video_id,
                "video_state": "SCHEDULED",
                "scheduled_publish_time": str(sched_ts),
                "description": description[:2200],
                "access_token": token,
            },
            timeout=60,
        )
        fin_resp.raise_for_status()
        return {
            "status": "scheduled",
            "video_id": video_id,
            "url": f"https://www.facebook.com/reel/{video_id}",
            "publish_at": datetime.fromtimestamp(sched_ts, tz=timezone.utc).isoformat(),
        }

    def _publish_fb_resumable_video(
        self,
        page_id: str,
        token: str,
        video_path: Path,
        title: str,
        description: str,
        sched_ts: int,
    ) -> Dict[str, Any]:
        file_size = video_path.stat().st_size
        start_resp = requests.post(
            f"{GRAPH_VIDEO_URL}/{page_id}/videos",
            data={
                "upload_phase": "start",
                "file_size": str(file_size),
                "access_token": token,
            },
            timeout=30,
        )
        start_resp.raise_for_status()
        start_data = start_resp.json()
        session_id = start_data["upload_session_id"]
        video_id = start_data["video_id"]
        start_offset = int(start_data["start_offset"])
        end_offset = int(start_data["end_offset"])

        with video_path.open("rb") as f:
            while start_offset < file_size:
                f.seek(start_offset)
                chunk = f.read(end_offset - start_offset)
                tr_resp = requests.post(
                    f"{GRAPH_VIDEO_URL}/{page_id}/videos",
                    data={
                        "upload_phase": "transfer",
                        "upload_session_id": session_id,
                        "start_offset": str(start_offset),
                        "access_token": token,
                    },
                    files={"video_file_chunk": ("chunk.mp4", chunk, "application/octet-stream")},
                    timeout=300,
                )
                tr_resp.raise_for_status()
                tr_data = tr_resp.json()
                new_start = int(tr_data["start_offset"])
                new_end = int(tr_data["end_offset"])
                if new_start == start_offset:
                    break
                start_offset, end_offset = new_start, new_end

        fin_resp = requests.post(
            f"{GRAPH_VIDEO_URL}/{page_id}/videos",
            data={
                "upload_phase": "finish",
                "upload_session_id": session_id,
                "title": title[:250],
                "description": description[:5000],
                "published": "false",
                "scheduled_publish_time": str(sched_ts),
                "access_token": token,
            },
            timeout=60,
        )
        fin_resp.raise_for_status()
        return {
            "status": "scheduled",
            "video_id": video_id,
            "url": f"https://www.facebook.com/reel/{video_id}",
            "publish_at": datetime.fromtimestamp(sched_ts, tz=timezone.utc).isoformat(),
        }

    def publish_for_channel(
        self,
        channel: Dict[str, Any],
        video_path: Path,
        thumbnail_path: Optional[Path],
        title: str,
        description: str,
        tags: list[str],
        publish_at_utc: datetime,
        format_type: str,
        platform_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        target = (platform_override or get_target_platform()).lower()
        results: Dict[str, Any] = {}
        if target in {"all", "youtube"}:
            try:
                results["youtube"] = self.publish_youtube(
                    channel, video_path, thumbnail_path, title, description, tags, publish_at_utc, format_type
                )
            except Exception as exc:
                results["youtube"] = {"status": "error", "error": str(exc)}
        if target in {"all", "facebook"}:
            try:
                results["facebook"] = self.publish_facebook(
                    channel, video_path, title, description, publish_at_utc, format_type
                )
            except Exception as exc:
                results["facebook"] = {"status": "error", "error": str(exc)}
        return results
