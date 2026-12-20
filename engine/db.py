"""Database layer: Supabase primary with automatic data/local_db.json offline fallback."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from engine.config import LOCAL_DB_PATH

try:
    from supabase import Client, create_client
except Exception:  # pragma: no cover
    Client = Any  # type: ignore
    create_client = None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_topic(topic: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (topic or "").lower()).strip()


class DatabaseClient:
    def __init__(
        self, local_path: Optional[Path] = None, use_supabase: bool = True
    ) -> None:
        self.local_path = local_path or LOCAL_DB_PATH
        self.local_path.parent.mkdir(parents=True, exist_ok=True)
        self._local_lock = threading.Lock()
        self._supabase: Optional[Client] = None
        url = os.getenv("SUPABASE_URL", "").strip()
        key = os.getenv("SUPABASE_KEY", "").strip()
        if use_supabase and url and key and create_client is not None:
            try:
                self._supabase = create_client(url, key)
            except Exception:
                self._supabase = None
        self._ensure_local_file()

    def _ensure_local_file(self) -> None:
        if not self.local_path.exists():
            initial = {
                "dashboard_settings": {
                    "brand_name": "Relic Archive",
                    "niche": "Ancient History & Lost Civilizations",
                    "active_platforms": "all",
                    "stagger_minutes": 5,
                },
                "used_topics": [],
                "videos": [],
                "used_media_ids": [],
                "job_locks": {},
                "activity_logs": [],
            }
            self.local_path.write_text(json.dumps(initial, indent=2), encoding="utf-8")

    def _read_local(self) -> Dict[str, Any]:
        with self._local_lock:
            self._ensure_local_file()
            return json.loads(self.local_path.read_text(encoding="utf-8"))

    def _write_local(self, data: Dict[str, Any]) -> None:
        with self._local_lock:
            self.local_path.write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
            )

    # ------------------------------------------------------------------
    # Anti-duplicate topics
    # ------------------------------------------------------------------
    def get_used_topics(self, limit: int = 200) -> List[str]:
        topics: List[str] = []
        if self._supabase is not None:
            try:
                resp = (
                    self._supabase.table("used_topics")
                    .select("topic")
                    .order("created_at", desc=True)
                    .limit(limit)
                    .execute()
                )
                topics = [row["topic"] for row in (resp.data or []) if row.get("topic")]
            except Exception:
                topics = []

        local = self._read_local()
        local_topics = [
            item["topic"] if isinstance(item, dict) else str(item)
            for item in local.get("used_topics", [])
        ]
        seen = set()
        merged: List[str] = []
        for t in topics + list(reversed(local_topics)):
            norm = _normalize_topic(t)
            if norm and norm not in seen:
                seen.add(norm)
                merged.append(t)
        return merged[:limit]

    def record_used_topic(
        self, topic: str, format_type: str = "short", region: str = "all"
    ) -> None:
        norm = _normalize_topic(topic)
        if not norm:
            return
        if self._supabase is not None:
            try:
                self._supabase.table("used_topics").upsert(
                    {
                        "topic": topic,
                        "normalized_topic": norm,
                        "format_type": format_type,
                        "region": region,
                    },
                    on_conflict="topic",
                ).execute()
            except Exception:
                pass

        local = self._read_local()
        existing = {
            _normalize_topic(i["topic"] if isinstance(i, dict) else str(i))
            for i in local.get("used_topics", [])
        }
        if norm not in existing:
            local.setdefault("used_topics", []).append(
                {
                    "topic": topic,
                    "normalized_topic": norm,
                    "format_type": format_type,
                    "region": region,
                    "created_at": _utc_now_iso(),
                }
            )
            self._write_local(local)

    # ------------------------------------------------------------------
    # Media ID deduplication (Pixabay)
    # ------------------------------------------------------------------
    def is_media_used(self, media_id: str, source: str = "pixabay") -> bool:
        key = f"{source}:{media_id}"
        local = self._read_local()
        if key in local.get("used_media_ids", []):
            return True
        if self._supabase is not None:
            try:
                resp = (
                    self._supabase.table("used_media_ids")
                    .select("id")
                    .eq("source", source)
                    .eq("media_id", str(media_id))
                    .limit(1)
                    .execute()
                )
                if resp.data:
                    return True
            except Exception:
                pass
        return False

    def record_used_media(
        self, media_id: str, source: str = "pixabay", language: str = "en"
    ) -> None:
        key = f"{source}:{media_id}"
        if self._supabase is not None:
            try:
                self._supabase.table("used_media_ids").upsert(
                    {"source": source, "media_id": str(media_id), "language": language},
                    on_conflict="source,media_id",
                ).execute()
            except Exception:
                pass

        local = self._read_local()
        media_list = local.setdefault("used_media_ids", [])
        if key not in media_list:
            media_list.append(key)
            # Keep local list bounded
            if len(media_list) > 5000:
                local["used_media_ids"] = media_list[-4000:]
            self._write_local(local)

    # ------------------------------------------------------------------
    # Videos & Publishing records
    # ------------------------------------------------------------------
    def record_video(self, payload: Dict[str, Any]) -> str:
        vid_id = str(uuid.uuid4())
        row = {"id": vid_id, "created_at": _utc_now_iso(), **payload}
        if self._supabase is not None:
            try:
                self._supabase.table("videos").insert(row).execute()
            except Exception:
                pass

        local = self._read_local()
        local.setdefault("videos", []).append(row)
        if len(local["videos"]) > 500:
            local["videos"] = local["videos"][-400:]
        self._write_local(local)
        return vid_id

    # ------------------------------------------------------------------
    # Job locks
    # ------------------------------------------------------------------
    def acquire_job_lock(
        self, lock_key: str, owner: str, ttl_minutes: int = 360
    ) -> bool:
        now = datetime.now(timezone.utc)
        expires = now + timedelta(minutes=ttl_minutes)
        if self._supabase is not None:
            try:
                resp = (
                    self._supabase.table("job_locks")
                    .select("*")
                    .eq("lock_key", lock_key)
                    .limit(1)
                    .execute()
                )
                if resp.data:
                    exp_str = resp.data[0].get("expires_at")
                    if exp_str and datetime.fromisoformat(exp_str.replace("Z", "+00:00")) > now:
                        return False
                self._supabase.table("job_locks").upsert(
                    {
                        "lock_key": lock_key,
                        "owner": owner,
                        "acquired_at": now.isoformat(),
                        "expires_at": expires.isoformat(),
                    },
                    on_conflict="lock_key",
                ).execute()
                return True
            except Exception:
                pass

        local = self._read_local()
        locks = local.setdefault("job_locks", {})
        existing = locks.get(lock_key)
        if existing:
            exp_dt = datetime.fromisoformat(existing["expires_at"])
            if exp_dt > now:
                return False
        locks[lock_key] = {
            "owner": owner,
            "acquired_at": now.isoformat(),
            "expires_at": expires.isoformat(),
        }
        self._write_local(local)
        return True

    def release_job_lock(self, lock_key: str) -> None:
        if self._supabase is not None:
            try:
                self._supabase.table("job_locks").delete().eq("lock_key", lock_key).execute()
            except Exception:
                pass
        local = self._read_local()
        local.get("job_locks", {}).pop(lock_key, None)
        self._write_local(local)

    # ------------------------------------------------------------------
    # Activity Logs
    # ------------------------------------------------------------------
    def log_activity(
        self,
        component: str,
        message: str,
        level: str = "INFO",
        run_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        entry = {
            "run_id": run_id,
            "level": level,
            "component": component,
            "message": message,
            "metadata": metadata or {},
            "created_at": _utc_now_iso(),
        }
        if self._supabase is not None:
            try:
                self._supabase.table("activity_logs").insert(entry).execute()
            except Exception:
                pass

        local = self._read_local()
        logs = local.setdefault("activity_logs", [])
        logs.append(entry)
        if len(logs) > 300:
            local["activity_logs"] = logs[-200:]
        self._write_local(local)

    # ------------------------------------------------------------------
    # Zero-Duplicate Comment Registry (local_db.json)
    # ------------------------------------------------------------------
    def is_video_commented(self, platform: str, video_id: str) -> bool:
        key = f"{str(platform).lower()}:{str(video_id).strip()}"
        if not video_id:
            return False
        local = self._read_local()
        return key in (local.get("commented_videos") or {})

    def mark_video_commented(self, platform: str, video_id: str) -> None:
        key = f"{str(platform).lower()}:{str(video_id).strip()}"
        if not video_id:
            return
        local = self._read_local()
        reg = local.setdefault("commented_videos", {})
        reg[key] = _utc_now_iso()
        if len(reg) > 1200:
            # Keep newest 900 entries
            sorted_items = sorted(reg.items(), key=lambda kv: str(kv[1]))
            local["commented_videos"] = dict(sorted_items[-900:])
        self._write_local(local)
