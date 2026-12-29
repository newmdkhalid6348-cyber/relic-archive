"""14-Platform Publisher: YouTube Data API v3 + Facebook Graph API v21.0 with quota handling & jitter."""

from __future__ import annotations

import logging
import os
import random
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from engine.config import get_target_platform
from engine.playlists import add_video_to_master_playlist

logger = logging.getLogger(__name__)

GRAPH_VERSION = "v21.0"
GRAPH_URL = f"https://graph.facebook.com/{GRAPH_VERSION}"
GRAPH_VIDEO_URL = f"https://graph-video.facebook.com/{GRAPH_VERSION}"

_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_TIMESTAMP_LINE_RE = re.compile(r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}\b")
_CAPTION_LABEL_RE = re.compile(
    r"^\s*(?:line\s*[12]|caption|hook|title)\s*:\s*", re.IGNORECASE | re.MULTILINE
)


def _strip_caption_artifacts(text: str) -> str:
    """Remove accidental prompt-label prefixes such as 'Line 1:', 'Line 2:', or URLs."""
    clean = _CAPTION_LABEL_RE.sub("", text or "")
    return _URL_RE.sub("", clean).strip()


def _sanitize_youtube_text(text: str) -> str:
    """Strip angle brackets (< and >) forbidden by YouTube Data API v3."""
    return (text or "").replace("<", "").replace(">", "").strip()


def _cap_youtube_tags(tags: list[str], max_total_chars: int = 480, max_count: int = 20) -> list[str]:
    """Strip illegal < > chars and keep YouTube tag list safely under the 500-char API limit."""
    cleaned: list[str] = []
    seen: set[str] = set()
    used_chars = 0
    for raw in tags or []:
        t = _sanitize_youtube_text(str(raw).replace(",", " "))
        t = re.sub(r"\s{2,}", " ", t).strip()
        if not t or t.lower() in seen:
            continue
        # Account for YouTube's internal comma/quote length counting
        cost = len(t) + (2 if " " in t else 0) + (1 if cleaned else 0)
        if used_chars + cost > max_total_chars:
            continue
        cleaned.append(t)
        seen.add(t.lower())
        used_chars += cost
        if len(cleaned) >= max_count:
            break
    return cleaned


def sanitize_youtube_title(
    title: str,
    format_type: str,
    max_chars: int = 70,
    hashtags: Optional[list[str]] = None,
) -> str:
    """
    Strip any URLs and enforce clean YouTube title:
    - Long/Medium: clean curiosity title <= max_chars (70 chars)
    - Shorts: <hook title> #Shorts + up to 4 localized #hashtags smartly fit <= 100 chars without chopping words
    """
    clean = _sanitize_youtube_text(_URL_RE.sub("", title or ""))
    clean = re.sub(r"\s{2,}", " ", clean).strip(" -|:")
    if not clean:
        clean = "Ancient Mystery"
    if format_type == "short":
        if "#shorts" not in clean.lower():
            suffix = " #Shorts"
            head_limit = max(20, max_chars - len(suffix))
            if len(clean) > head_limit:
                # Preserve trailing Part/Teil/Parte/Partie/episode badge instead of chopping it to "Teil #Shorts"
                badge_m = re.search(
                    r"\s*[\(\[]?(?:Part|Parte|Partie|Teil)\s*\d+/\d+|第\d+話/全\d+回|\d+부/\d+부[\)\]]?$",
                    clean,
                    flags=re.IGNORECASE,
                )
                if badge_m:
                    badge_str = badge_m.group(0).strip()
                    prefix = clean[: badge_m.start()].strip(" -|:,")
                    avail = max(12, head_limit - len(badge_str) - 1)
                    if len(prefix) > avail:
                        prefix = prefix[:avail].rsplit(" ", 1)[0].strip(" ,.-:") or prefix[:avail]
                    clean = f"{prefix} {badge_str}".strip()
                else:
                    clean = clean[:head_limit].rsplit(" ", 1)[0].strip(" ,.-:") or clean[:head_limit]
            base = f"{clean}{suffix}"
        else:
            if len(clean) > max_chars:
                clean = clean[:max_chars].rsplit(" ", 1)[0].strip(" ,.-:") or clean[:max_chars]
            base = clean

        # Smartly fit up to 4 localized hashtags inside 100 chars without cutting any word/tag
        if hashtags:
            added = 0
            for raw_tag in hashtags:
                clean_token = re.sub(r"[^\w]", "", str(raw_tag or "").strip().lstrip("#"), flags=re.UNICODE)
                if not clean_token:
                    continue
                tag = f"#{clean_token}"
                if tag.lower() == "#shorts" or tag.lower() in base.lower():
                    continue
                candidate = f"{base} {tag}"
                if len(candidate) <= 100:
                    base = candidate
                    added += 1
                if added >= 4:
                    break
        return base[:100]

    if len(clean) > max_chars:
        clean = clean[:max_chars].rsplit(" ", 1)[0].strip(" ,.-:") or clean[:max_chars]
    return clean


def strip_video_chapters(description: str) -> str:
    """Ensure YouTube descriptions never include video chapter timestamps."""
    lines = [
        line for line in (description or "").splitlines()
        if not _TIMESTAMP_LINE_RE.match(line)
    ]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _dedupe_hashtags(tags: list[str], limit: int = 5) -> list[str]:
    """Deduplicate hashtags accent-insensitively and strip platform-spam tags."""
    _skip = {"shorts", "short", "youtubeshorts", "reels", "fbreels", "fyp", "viral", "foryou", "foryoupage"}
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        token = re.sub(r"[^\w]", "", str(raw or "").strip().lstrip("#"), flags=re.UNICODE)
        if not token:
            continue
        norm_key = "".join(
            ch for ch in unicodedata.normalize("NFKD", token.lower()) if not unicodedata.combining(ch)
        )
        if not norm_key or norm_key in _skip or norm_key in seen:
            continue
        seen.add(norm_key)
        out.append(f"#{token}")
        if len(out) >= limit:
            break
    return out


def format_facebook_caption(
    title: str,
    description: str,
    hashtags: Optional[list[str]] = None,
    language: str = "en",
) -> str:
    """
    Strictly 3-part Facebook caption (separated by 1 blank line each, ZERO URLs):
      1. Title: 1 short catchy line (NO #hashtags)
      2. Description: 1 short paragraph (max 2-3 lines, NO #hashtags)
      3. Hashtag block: 4-5 unique accent-deduped hashtags at the very bottom
    """
    clean_title = _strip_caption_artifacts(title or "")
    clean_title = re.sub(r"#[^\s#]+", "", clean_title)
    clean_title = re.sub(r"\s{2,}", " ", clean_title).strip(" -|:")
    clean_title = clean_title[:120] or "Ancient Unsolved Mystery"

    clean_desc = _strip_caption_artifacts(description or "")
    raw_tags: list[str] = list(hashtags or [])
    raw_tags.extend(re.findall(r"#[^\s#]+", clean_desc))
    tag_list = _dedupe_hashtags(raw_tags, limit=5)

    body_lines: list[str] = []
    for raw_line in clean_desc.splitlines():
        line = re.sub(r"#[^\s#]+", "", raw_line)
        line = re.sub(r"\s{2,}", " ", line).strip(" -|:")
        if not line or line.startswith("🎬") or len(line) < 8:
            continue
        if line.lower() == clean_title.lower():
            continue
        body_lines.append(line)

    # Keep a single compact paragraph (2-3 sentences max, ~280 chars)
    joined_body = " ".join(body_lines)
    if joined_body:
        sentences = [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", joined_body) if s.strip()]
        short_para = " ".join(sentences[:3]).strip()
        if len(short_para) > 300:
            short_para = short_para[:300].rsplit(" ", 1)[0].strip(" ,;:-") or short_para[:300]
    else:
        short_para = clean_title

    parts = [clean_title, short_para]
    if tag_list:
        parts.append(" ".join(tag_list))
    return "\n\n".join(parts).strip()


def sanitize_facebook_reel_caption(
    title: str,
    description: str,
    language: str = "en",
    hashtags: Optional[list[str]] = None,
) -> str:
    """Backward-compatible wrapper returning the strict 3-part Facebook caption (ZERO URLs)."""
    return format_facebook_caption(title, description, hashtags=hashtags, language=language)


class Publisher:
    def __init__(self) -> None:
        self.yt_client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
        self.yt_client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
        self.jitter_min_sec = int(os.getenv("API_JITTER_MIN_SEC", "180"))  # 3 min
        self.jitter_max_sec = int(os.getenv("API_JITTER_MAX_SEC", "720"))  # 12 min
        self._api_calls_done = 0

    def _apply_api_jitter(self) -> None:
        """Apply randomized 3-12 min jitter between platform API upload calls."""
        if self._api_calls_done > 0 and self.jitter_max_sec > 0:
            low = min(self.jitter_min_sec, self.jitter_max_sec)
            high = max(self.jitter_min_sec, self.jitter_max_sec)
            delay = random.randint(low, high)
            logger.info("Applying %ds randomized API jitter before next upload.", delay)
            time.sleep(delay)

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

    @staticmethod
    def _is_youtube_quota_error(exc: Exception) -> bool:
        msg = str(exc)
        if isinstance(exc, HttpError):
            status = getattr(exc.resp, "status", None)
            if status == 403 and any(
                k in msg for k in ("quotaExceeded", "uploadLimitExceeded", "rateLimitExceeded")
            ):
                return True
        return any(k in msg for k in ("quotaExceeded", "uploadLimitExceeded"))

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
        hashtags: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        refresh_token = os.getenv(channel["youtube_token_env"], "").strip()
        if not refresh_token or not self.yt_client_id or not self.yt_client_secret:
            return {"status": "skipped", "reason": "Missing YouTube credentials"}

        self._apply_api_jitter()
        youtube = self._build_youtube_service(refresh_token)
        clean_desc = _sanitize_youtube_text(strip_video_chapters(description))
        title_hashtags = hashtags if hashtags is not None else re.findall(r"#[^\s#]+", clean_desc)
        yt_title = _sanitize_youtube_text(
            sanitize_youtube_title(title, format_type, max_chars=70, hashtags=title_hashtags)
        )
        safe_tags = _cap_youtube_tags(tags, max_total_chars=480, max_count=20)

        body = {
            "snippet": {
                "title": yt_title[:100],
                "description": clean_desc[:5000],
                "tags": safe_tags,
                "categoryId": "27",
                "defaultLanguage": channel["youtube_language"],
                "defaultAudioLanguage": channel["youtube_language"],
            },
            "status": {
                "privacyStatus": "private",
                "publishAt": publish_at_utc.astimezone(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                "selfDeclaredMadeForKids": False,
                "embeddable": True,
                "publicStatsViewable": True,
            },
        }

        media = MediaFileUpload(
            str(video_path), chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4"
        )
        req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            _, response = req.next_chunk()

        self._api_calls_done += 1
        video_id = response["id"]
        if thumbnail_path and thumbnail_path.exists() and format_type != "short":
            try:
                youtube.thumbnails().set(
                    videoId=video_id,
                    media_body=MediaFileUpload(str(thumbnail_path), mimetype="image/jpeg"),
                ).execute()
            except Exception as thumb_exc:
                logger.warning("Thumbnail upload skipped for %s: %s", video_id, thumb_exc)

        yt_url = (
            f"https://www.youtube.com/shorts/{video_id}"
            if format_type == "short"
            else f"https://www.youtube.com/watch?v={video_id}"
        )
        playlist_info: Optional[Dict[str, str]] = None
        if format_type != "short":
            try:
                playlist_info = add_video_to_master_playlist(youtube, channel, video_id)
            except Exception as pl_exc:
                logger.warning("Playlist assignment skipped for %s: %s", video_id, pl_exc)

        out: Dict[str, Any] = {
            "status": "scheduled",
            "video_id": video_id,
            "url": yt_url,
            "publish_at": body["status"]["publishAt"],
        }
        if playlist_info:
            out["playlist_id"] = playlist_info.get("playlist_id")
            out["playlist_url"] = playlist_info.get("url")
        return out

    def configure_youtube_channel_metadata(self, channel: Dict[str, Any]) -> Dict[str, Any]:
        """Set target country, localized series description, and keywords via YouTube Data API v3."""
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

    def configure_facebook_page_bio(self, channel: Dict[str, Any]) -> Dict[str, Any]:
        """Update Facebook Page about/description bio via Graph API v21.0."""
        page_id = os.getenv(channel["fb_page_id_env"], "").strip()
        token = os.getenv(channel["fb_token_env"], "").strip()
        if not page_id or not token:
            return {"status": "skipped", "reason": "Missing FB credentials"}
        resp = requests.post(
            f"{GRAPH_URL}/{page_id}",
            data={
                "about": channel["channel_description"][:255],
                "description": channel["channel_description"],
                "access_token": token,
            },
            timeout=20,
        )
        if not resp.ok:
            return {"status": "error", "http": resp.status_code, "detail": resp.text[:200]}
        return {"status": "updated", "page_id": page_id}

    def fetch_facebook_video_insights(
        self,
        channel: Dict[str, Any],
        video_id: str,
        metrics: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        """
        Safely fetch Facebook Graph API video_insights (requires `read_insights` scope on token).
        Never logs or returns access tokens.
        """
        token = os.getenv(channel["fb_token_env"], "").strip()
        vid = str(video_id or "").strip()
        if not token or not vid:
            return {"status": "skipped", "reason": "Missing FB token or video_id"}
        metric_list = metrics or [
            "total_video_views",
            "total_video_impressions",
            "total_video_avg_time_watched",
        ]
        try:
            resp = requests.get(
                f"{GRAPH_URL}/{vid}/video_insights",
                params={"metric": ",".join(metric_list), "access_token": token},
                timeout=20,
            )
            if not resp.ok:
                return {"status": "error", "http": resp.status_code, "video_id": vid}
            parsed: Dict[str, Any] = {}
            for item in (resp.json() or {}).get("data", []):
                name = item.get("name")
                vals = item.get("values") or []
                if name and vals:
                    parsed[name] = vals[0].get("value")
            return {"status": "ok", "video_id": vid, "metrics": parsed}
        except Exception as exc:
            return {"status": "error", "video_id": vid, "detail": type(exc).__name__}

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
        thumbnail_path: Optional[Path] = None,
        hashtags: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        page_id = os.getenv(channel["fb_page_id_env"], "").strip()
        page_token = os.getenv(channel["fb_token_env"], "").strip()
        if not page_id or not page_token:
            return {"status": "skipped", "reason": "Missing Facebook Page ID or Token"}

        self._apply_api_jitter()
        sched_ts = self._ensure_fb_schedule_ts(publish_at_utc)
        clean_fb_title = re.sub(r"#[^\s#]+", "", _strip_caption_artifacts(title or "")).strip()
        clean_fb_title = re.sub(r"\s{2,}", " ", clean_fb_title).strip(" -|:")[:120]
        fb_caption = format_facebook_caption(
            title,
            description,
            hashtags=hashtags,
            language=channel.get("language", "en"),
        )
        if format_type == "short":
            try:
                result = self._publish_fb_reel(
                    page_id, page_token, video_path, fb_caption, sched_ts
                )
            except Exception as reel_exc:
                logger.warning(
                    "FB video_reels failed for page %s (%s) — falling back to /videos resumable upload.",
                    page_id,
                    reel_exc,
                )
                result = self._publish_fb_resumable_video(
                    page_id, page_token, video_path, clean_fb_title[:70], fb_caption, sched_ts
                )
        else:
            # 16:9 horizontal videos strictly use standard horizontal /videos endpoint
            result = self._publish_fb_resumable_video(
                page_id,
                page_token,
                video_path,
                clean_fb_title,
                fb_caption,
                sched_ts,
                thumbnail_path=thumbnail_path,
            )
        self._api_calls_done += 1
        return result

    def _publish_fb_reel(
        self,
        page_id: str,
        token: str,
        video_path: Path,
        description: str,
        sched_ts: int,
    ) -> Dict[str, Any]:
        file_size = video_path.stat().st_size
        last_err: Optional[Exception] = None

        for attempt in range(3):
            try:
                start_resp = requests.post(
                    f"{GRAPH_URL}/{page_id}/video_reels",
                    data={"upload_phase": "start", "access_token": token},
                    timeout=30,
                )
                if not start_resp.ok:
                    raise RuntimeError(f"FB reel start {start_resp.status_code}: {start_resp.text[:300]}")
                start_data = start_resp.json()
                video_id = start_data["video_id"]
                upload_url = start_data["upload_url"]

                with video_path.open("rb") as f:
                    up_resp = requests.post(
                        upload_url,
                        headers={
                            "Authorization": f"OAuth {token}",
                            "offset": "0",
                            "file_size": str(file_size),
                            "Content-Type": "application/octet-stream",
                        },
                        data=f,
                        timeout=300,
                    )
                if not up_resp.ok:
                    raise RuntimeError(f"FB rupload {up_resp.status_code}: {up_resp.text[:300]}")

                fin_resp = requests.post(
                    f"{GRAPH_URL}/{page_id}/video_reels",
                    data={
                        "upload_phase": "finish",
                        "video_id": video_id,
                        "video_state": "SCHEDULED",
                        "scheduled_publish_time": str(sched_ts),
                        "description": _URL_RE.sub("", description)[:2200].strip(),
                        "access_token": token,
                    },
                    timeout=60,
                )
                if not fin_resp.ok:
                    raise RuntimeError(f"FB reel finish {fin_resp.status_code}: {fin_resp.text[:300]}")

                return {
                    "status": "scheduled",
                    "video_id": video_id,
                    "url": f"https://www.facebook.com/reel/{video_id}",
                    "publish_at": datetime.fromtimestamp(sched_ts, tz=timezone.utc).isoformat(),
                }
            except Exception as exc:
                last_err = exc
                logger.warning("FB reel upload attempt %d/3 failed for page %s: %s", attempt + 1, page_id, exc)
                if attempt < 2:
                    time.sleep(5 * (attempt + 1))

        raise RuntimeError(f"FB reel upload failed after 3 attempts: {last_err}")

    def _publish_fb_resumable_video(
        self,
        page_id: str,
        token: str,
        video_path: Path,
        title: str,
        description: str,
        sched_ts: int,
        thumbnail_path: Optional[Path] = None,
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
        if thumbnail_path and thumbnail_path.exists():
            try:
                with thumbnail_path.open("rb") as thumb_f:
                    t_resp = requests.post(
                        f"{GRAPH_URL}/{video_id}/thumbnails",
                        data={"is_preferred": "true", "access_token": token},
                        files={"source": (thumbnail_path.name, thumb_f, "image/jpeg")},
                        timeout=30,
                    )
                if not t_resp.ok:
                    logger.warning("FB thumbnail upload skipped for %s (%s): %s", video_id, t_resp.status_code, t_resp.text[:200])
            except Exception as thumb_exc:
                logger.warning("FB thumbnail upload skipped for %s: %s", video_id, thumb_exc)
        return {
            "status": "scheduled",
            "video_id": video_id,
            "url": f"https://www.facebook.com/{page_id}/videos/{video_id}",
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
        fb_description: Optional[str] = None,
        hashtags: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        target = (platform_override or get_target_platform()).lower()
        results: Dict[str, Any] = {}
        if target in {"all", "youtube"}:
            try:
                results["youtube"] = self.publish_youtube(
                    channel,
                    video_path,
                    thumbnail_path,
                    title,
                    description,
                    tags,
                    publish_at_utc,
                    format_type,
                    hashtags=hashtags,
                )
            except Exception as exc:
                if self._is_youtube_quota_error(exc):
                    logger.warning(
                        "YouTube quota/upload limit exceeded for %s — continuing to Facebook: %s",
                        channel["language"],
                        exc,
                    )
                    results["youtube"] = {"status": "quota_exceeded", "error": str(exc)}
                else:
                    logger.warning("YouTube upload error for %s: %s", channel["language"], exc)
                    results["youtube"] = {"status": "error", "error": str(exc)}
        if target in {"all", "facebook"}:
            try:
                results["facebook"] = self.publish_facebook(
                    channel,
                    video_path,
                    title,
                    fb_description or description,
                    publish_at_utc,
                    format_type,
                    thumbnail_path=thumbnail_path,
                    hashtags=hashtags,
                )
            except Exception as exc:
                logger.warning("Facebook upload error for %s: %s", channel["language"], exc)
                results["facebook"] = {"status": "error", "error": str(exc)}
        return results
