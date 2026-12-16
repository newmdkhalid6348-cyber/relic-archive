"""YouTube Master Playlist manager with local JSON cache (zero secrets stored)."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from engine.config import BASE_DIR

logger = logging.getLogger(__name__)

PLAYLISTS_CACHE_PATH = BASE_DIR / "data" / "playlists_cache.json"

MASTER_PLAYLIST_TITLES: Dict[str, str] = {
    "en": "Relic Archive — Full Documentaries",
    "es": "Relic Archive Español — Documentales Completos",
    "de": "Relic Archive Deutsch — Ganze Dokumentationen",
    "fr": "Relic Archive Français — Documentaires Complets",
    "pt": "Relic Archive Português — Documentários Completos",
    "ja": "Relic Archive 日本語 — 完全版ドキュメンタリー",
    "ko": "Relic Archive 한국어 — 전체 다큐멘タリー",
    "hi": "Relic Archive — Full Documentaries (Hindi)",
}


def get_master_playlist_title(channel: Dict[str, Any]) -> str:
    lang = (channel.get("language") or "en").lower()
    if lang in MASTER_PLAYLIST_TITLES:
        return MASTER_PLAYLIST_TITLES[lang]
    brand = (channel.get("brand_name") or "Relic Archive").strip()
    return f"{brand} — Full Documentaries"


def load_playlists_cache(cache_path: Path = PLAYLISTS_CACHE_PATH) -> Dict[str, Dict[str, str]]:
    try:
        if cache_path.exists():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception as exc:
        logger.warning("Could not read playlists cache %s: %s", cache_path, exc)
    return {}


def save_playlists_cache(
    cache: Dict[str, Dict[str, str]],
    cache_path: Path = PLAYLISTS_CACHE_PATH,
) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        sanitized: Dict[str, Dict[str, str]] = {}
        for lang, info in cache.items():
            if not isinstance(info, dict) or not info.get("playlist_id"):
                continue
            pid = str(info["playlist_id"]).strip()
            sanitized[str(lang)] = {
                "playlist_id": pid,
                "title": str(info.get("title", "")).strip(),
                "url": f"https://www.youtube.com/playlist?list={pid}",
                "updated_at": str(
                    info.get("updated_at") or datetime.now(timezone.utc).isoformat()
                ),
            }
        tmp = cache_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(sanitized, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache_path)
    except Exception as exc:
        logger.warning("Could not save playlists cache %s: %s", cache_path, exc)


def get_playlist_env_name(language: str) -> str:
    lang = (language or "en").strip().lower()
    return "YOUTUBE_PLAYLIST_ID" if lang == "en" else f"YOUTUBE_PLAYLIST_ID_{lang.upper()}"


def get_cached_playlist_url(
    language: str,
    cache_path: Path = PLAYLISTS_CACHE_PATH,
) -> Optional[str]:
    env_pid = os.getenv(get_playlist_env_name(language), "").strip()
    if env_pid:
        return f"https://www.youtube.com/playlist?list={env_pid}"
    cache = load_playlists_cache(cache_path)
    entry = cache.get(language)
    if isinstance(entry, dict) and entry.get("playlist_id"):
        return f"https://www.youtube.com/playlist?list={entry['playlist_id']}"
    return None


def _norm_pl_title(title: str) -> str:
    return " ".join((title or "").lower().strip().split())


def ensure_master_playlist(
    youtube: Any,
    channel: Dict[str, Any],
    cache_path: Path = PLAYLISTS_CACHE_PATH,
) -> Optional[Dict[str, str]]:
    """Return existing cached/API Master Playlist or create it publicly once."""
    lang = str(channel.get("language", "en")).lower()
    target_title = get_master_playlist_title(channel)
    norm_target = _norm_pl_title(target_title)

    cache = load_playlists_cache(cache_path)
    cached = cache.get(lang)
    if isinstance(cached, dict) and cached.get("playlist_id"):
        pid = str(cached["playlist_id"]).strip()
        return {
            "playlist_id": pid,
            "title": str(cached.get("title") or target_title),
            "url": f"https://www.youtube.com/playlist?list={pid}",
        }

    env_pid = os.getenv(get_playlist_env_name(lang), "").strip()
    if env_pid:
        entry = {
            "playlist_id": env_pid,
            "title": target_title,
            "url": f"https://www.youtube.com/playlist?list={env_pid}",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        cache[lang] = entry
        save_playlists_cache(cache, cache_path)
        return entry

    # Check existing playlists via playlists.list(mine=True) to prevent duplicates
    found_id: Optional[str] = None
    found_title = target_title
    try:
        page_token: Optional[str] = None
        for _ in range(3):
            req = youtube.playlists().list(
                part="snippet",
                mine=True,
                maxResults=50,
                **({"pageToken": page_token} if page_token else {}),
            )
            resp = req.execute()
            for item in resp.get("items") or []:
                snip = item.get("snippet") or {}
                item_title = str(snip.get("title", "")).strip()
                if _norm_pl_title(item_title) == norm_target:
                    found_id = str(item.get("id", "")).strip()
                    found_title = item_title
                    break
            if found_id:
                break
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
    except Exception as exc:
        logger.warning("YouTube playlists.list failed for %s: %s", lang, exc)

    if not found_id:
        try:
            created = (
                youtube.playlists()
                .insert(
                    part="snippet,status",
                    body={
                        "snippet": {
                            "title": target_title,
                            "description": str(channel.get("channel_description", "")).strip()[:4500],
                            "defaultLanguage": str(channel.get("youtube_language", lang)),
                        },
                        "status": {"privacyStatus": "public"},
                    },
                )
                .execute()
            )
            found_id = str(created.get("id", "")).strip()
        except Exception as exc:
            logger.warning("YouTube playlists.insert failed for %s: %s", lang, exc)
            return None

    if not found_id:
        return None

    entry = {
        "playlist_id": found_id,
        "title": found_title,
        "url": f"https://www.youtube.com/playlist?list={found_id}",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    cache[lang] = entry
    save_playlists_cache(cache, cache_path)
    return entry


def add_video_to_master_playlist(
    youtube: Any,
    channel: Dict[str, Any],
    video_id: str,
    cache_path: Path = PLAYLISTS_CACHE_PATH,
) -> Optional[Dict[str, str]]:
    """Add a YouTube Long video (8-12m or 30-40m) to the channel's Master Playlist."""
    if not video_id or not str(video_id).strip():
        return None
    try:
        playlist = ensure_master_playlist(youtube, channel, cache_path=cache_path)
        if not playlist or not playlist.get("playlist_id"):
            return None
        youtube.playlistItems().insert(
            part="snippet",
            body={
                "snippet": {
                    "playlistId": playlist["playlist_id"],
                    "resourceId": {
                        "kind": "youtube#video",
                        "videoId": str(video_id).strip(),
                    },
                }
            },
        ).execute()
        return playlist
    except Exception as exc:
        logger.warning(
            "Failed adding %s (%s) to master playlist: %s",
            video_id,
            channel.get("language", "?"),
            exc,
        )
        return None
