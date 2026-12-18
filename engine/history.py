"""Persistent JSON History & >65% Uniqueness / Anti-Repeat Engine + 5-Part Series Tracker."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine.config import BASE_DIR

HISTORY_PATH = BASE_DIR / "data" / "history.json"
SIMILARITY_THRESHOLD = 0.65


def normalize_text(text: str) -> str:
    """Normalize text for similarity & duplicate checks across Latin and CJK."""
    text = (text or "").lower().strip()
    text = re.sub(r"#\S+", " ", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def compute_script_hash(scenes: List[Dict[str, str]]) -> str:
    joined = "\n".join(normalize_text(s.get("narration", "")) for s in scenes)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def compute_description_signature(description: str) -> str:
    norm = normalize_text(description)[:400]
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def text_similarity(a: str, b: str) -> float:
    """Combined SequenceMatcher and token Jaccard similarity (0.0..1.0)."""
    na = normalize_text(a)
    nb = normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    seq_ratio = SequenceMatcher(None, na, nb).ratio()
    ta = set(na.split())
    tb = set(nb.split())
    jaccard = (len(ta & tb) / len(ta | tb)) if (ta and tb) else 0.0
    return max(seq_ratio, jaccard)


def hashtag_set_similarity(tags_a: List[str], tags_b: List[str]) -> float:
    sa = {normalize_text(t) for t in tags_a if normalize_text(t)}
    sb = {normalize_text(t) for t in tags_b if normalize_text(t)}
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


class HistoryManager:
    def __init__(self, history_path: Optional[Path] = None) -> None:
        self.path = history_path or HISTORY_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._ensure_file()

    def _ensure_file(self) -> None:
        if not self.path.exists():
            self.path.write_text(
                json.dumps({"version": 1, "entries": [], "series_state": {}}, indent=2),
                encoding="utf-8",
            )

    def _read(self) -> Dict[str, Any]:
        with self._lock:
            self._ensure_file()
            return json.loads(self.path.read_text(encoding="utf-8"))

    def _write(self, data: Dict[str, Any]) -> None:
        with self._lock:
            self.path.write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
            )

    def is_topic_unique(
        self, candidate_topic: str, threshold: float = SIMILARITY_THRESHOLD
    ) -> Tuple[bool, Optional[str]]:
        data = self._read()
        seen_topics = {
            e.get("topic", "") for e in data.get("entries", []) if e.get("topic")
        }
        for prev in seen_topics:
            sim = text_similarity(candidate_topic, prev)
            if sim > threshold:
                return False, f"Topic similarity {sim:.2f} > {threshold} with '{prev}'"
        return True, None

    def check_content_uniqueness(
        self,
        language: str,
        title: str,
        description: str,
        hashtags: List[str],
        scenes: List[Dict[str, str]],
        threshold: float = SIMILARITY_THRESHOLD,
    ) -> Tuple[bool, Optional[str]]:
        """Reject >65% similarity on title, description, hashtags, or identical script hash."""
        data = self._read()
        script_hash = compute_script_hash(scenes)
        desc_sig = compute_description_signature(description)

        for entry in data.get("entries", []):
            if entry.get("language") != language:
                continue
            if entry.get("script_hash") == script_hash:
                return False, "Exact script hash match"
            if entry.get("description_signature") == desc_sig:
                return False, "Exact description signature match"
            title_sim = text_similarity(title, entry.get("title", ""))
            if title_sim > threshold:
                return False, f"Title similarity {title_sim:.2f} > {threshold}"
            desc_sim = text_similarity(description, entry.get("description", ""))
            if desc_sim > threshold:
                return False, f"Description similarity {desc_sim:.2f} > {threshold}"
            tag_sim = hashtag_set_similarity(hashtags, entry.get("hashtags", []))
            if tag_sim > threshold:
                return False, f"Hashtag overlap {tag_sim:.2f} > {threshold}"
        return True, None

    def get_next_series_episode(
        self, language: str, topic_hint: Optional[str] = None
    ) -> Tuple[str, int, Optional[str]]:
        """
        Return (series_id, episode_number 1..5, series_theme_or_none) for a 5-part mini-series.
        Advances episode on record_entry().
        """
        data = self._read()
        state = data.get("series_state", {}).get(language)
        if not state or int(state.get("episode", 5)) >= 5:
            series_id = f"{language}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M')}"
            return series_id, 1, topic_hint
        return (
            state["series_id"],
            int(state["episode"]) + 1,
            state.get("theme"),
        )

    def record_entry(
        self,
        language: str,
        slot_type: str,
        format_type: str,
        topic: str,
        title: str,
        description: str,
        hashtags: List[str],
        scenes: List[Dict[str, str]],
        publish_date_bdt: str,
        publish_at_utc: str,
        youtube_video_id: Optional[str] = None,
        facebook_video_id: Optional[str] = None,
        series_id: Optional[str] = None,
        episode_num: Optional[int] = None,
        series_theme: Optional[str] = None,
    ) -> None:
        data = self._read()
        entry = {
            "language": language,
            "slot_type": slot_type,
            "format_type": format_type,
            "topic": topic,
            "normalized_title": normalize_text(title),
            "title": title,
            "description": description[:600],
            "description_signature": compute_description_signature(description),
            "hashtags": hashtags,
            "script_hash": compute_script_hash(scenes),
            "series_id": series_id,
            "episode_num": episode_num,
            "publish_date_bdt": publish_date_bdt,
            "publish_at_utc": publish_at_utc,
            "youtube_video_id": youtube_video_id,
            "facebook_video_id": facebook_video_id,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        entries = data.setdefault("entries", [])
        entries.append(entry)
        if len(entries) > 2000:
            data["entries"] = entries[-1500:]

        if format_type == "short" and series_id and episode_num:
            data.setdefault("series_state", {})[language] = {
                "series_id": series_id,
                "episode": episode_num,
                "theme": series_theme or topic,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        self._write(data)

    def get_long_video_for_date(
        self, language: str, publish_date_bdt: str
    ) -> Optional[Dict[str, Any]]:
        """Find today's Long Video (medium or deep_dive) for the given language & BDT date."""
        data = self._read()
        for entry in reversed(data.get("entries", [])):
            if (
                entry.get("language") == language
                and entry.get("slot_type") == "long"
                and entry.get("publish_date_bdt") == publish_date_bdt
                and (entry.get("youtube_video_id") or entry.get("facebook_video_id"))
            ):
                return entry
        # Fallback: most recent Long Video for this language if date spans midnight BDT
        for entry in reversed(data.get("entries", [])):
            if (
                entry.get("language") == language
                and entry.get("slot_type") == "long"
                and (entry.get("youtube_video_id") or entry.get("facebook_video_id"))
            ):
                return entry
        return None

    def get_today_slot_statuses(
        self, language: str, publish_date_bdt: str
    ) -> Dict[str, Dict[str, Any]]:
        data = self._read()
        out: Dict[str, Dict[str, Any]] = {}
        for entry in data.get("entries", []):
            if (
                entry.get("language") == language
                and entry.get("publish_date_bdt") == publish_date_bdt
            ):
                out[entry.get("slot_type", "")] = entry
        return out

    def get_recent_titles(self, language: str, limit: int = 8) -> List[str]:
        """Return recent titles for a language to rotate hook angles and avoid repetitive phrasing."""
        data = self._read()
        titles = [
            str(e.get("title", "")).strip()
            for e in reversed(data.get("entries", []))
            if e.get("language") == language and e.get("title")
        ]
        return titles[:limit]

    def enforce_short_rolling_cap_and_gap(
        self,
        language: str,
        target_publish_utc: datetime,
        min_gap_hours: float = 4.0,
        max_per_24h: int = 3,
    ) -> datetime:
        """
        Safeguard: never exceed `max_per_24h` Shorts/Reels in any rolling 24h window
        and guarantee at least `min_gap_hours` between consecutive Shorts/Reels.
        """
        data = self._read()
        short_dts: List[datetime] = []
        for entry in data.get("entries", []):
            if entry.get("language") != language or entry.get("format_type") != "short":
                continue
            raw_pub = str(entry.get("publish_at_utc", "")).strip()
            if not raw_pub:
                continue
            try:
                dt = datetime.fromisoformat(raw_pub.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                short_dts.append(dt.astimezone(timezone.utc))
            except Exception:
                continue

        if not short_dts:
            return target_publish_utc

        short_dts.sort()
        candidate = target_publish_utc.astimezone(timezone.utc)
        min_gap = timedelta(hours=min_gap_hours, minutes=5)

        for _ in range(12):
            # 1. Enforce minimum gap after any prior Short within < min_gap_hours
            bumped = False
            for dt in short_dts:
                if abs((candidate - dt).total_seconds()) < min_gap_hours * 3600:
                    candidate = max(candidate, dt + min_gap)
                    bumped = True
            # 2. Enforce <= max_per_24h in rolling 24h window ending at candidate
            win_start = candidate - timedelta(hours=24)
            in_window = [dt for dt in short_dts if win_start < dt <= candidate]
            if len(in_window) >= max_per_24h:
                oldest = min(in_window)
                candidate = max(candidate, oldest + timedelta(hours=24, minutes=5))
                bumped = True
            if not bumped:
                break
        return candidate
