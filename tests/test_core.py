"""Unit tests for Relic Archive core logic."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from engine.config import (
    compute_publish_time_utc,
    get_channels,
    resolve_font_for_language,
    resolve_slot_and_mode,
)
from engine.db import DatabaseClient
from engine.media_fetcher import sanitize_flux_prompt
from engine.voice_synthesizer import _split_text_sentence_safe


def test_seven_channels_configured() -> None:
    all_ch = get_channels("all")
    assert len(all_ch) == 7
    assert len(get_channels("asia")) == 2
    assert len(get_channels("west")) == 5
    langs = {c["language"] for c in all_ch}
    assert langs == {"en", "es", "de", "fr", "pt", "ja", "ko"}


def test_staggered_publish_times_five_minutes_apart() -> None:
    now = datetime(2026, 12, 13, 19, 23, tzinfo=timezone.utc)
    times = [compute_publish_time_utc("night_mega", i, now_utc=now) for i in range(7)]
    for i in range(7):
        assert times[i].hour == 1
        assert times[i].minute == i * 5


def test_slot_and_mode_resolution() -> None:
    # 00:23 UTC -> Asia Shorts
    assert resolve_slot_and_mode("auto", "auto", datetime(2026, 12, 14, 0, 23, tzinfo=timezone.utc)) == (
        "asia_shorts",
        "short",
        "asia",
    )
    # 08:23 UTC -> West Shorts
    assert resolve_slot_and_mode("auto", "auto", datetime(2026, 12, 14, 8, 23, tzinfo=timezone.utc)) == (
        "west_shorts",
        "short",
        "west",
    )
    # Monday 19:23 UTC -> Medium (8-12m)
    assert resolve_slot_and_mode("auto", "auto", datetime(2026, 12, 14, 19, 23, tzinfo=timezone.utc)) == (
        "night_mega",
        "medium",
        "all",
    )
    # Friday 19:23 UTC -> Deep-Dive (30-40m)
    assert resolve_slot_and_mode("auto", "auto", datetime(2026, 12, 18, 19, 23, tzinfo=timezone.utc)) == (
        "night_mega",
        "deep_dive",
        "all",
    )
    # Tuesday 19:23 UTC -> 2nd Shorts
    assert resolve_slot_and_mode("auto", "auto", datetime(2026, 12, 15, 19, 23, tzinfo=timezone.utc)) == (
        "night_mega",
        "short",
        "all",
    )


def test_font_resolution_and_prompt_sanitization() -> None:
    assert resolve_font_for_language("en")
    assert resolve_font_for_language("ja")
    assert resolve_font_for_language("ko")

    sanitized = sanitize_flux_prompt("Ancient temple with real human face and watermark logo")
    assert "watermark" not in sanitized.lower().split("no watermarks")[0]
    assert "Dark Obsidian" in sanitized
    assert "Antique Gold" in sanitized


def test_offline_db_deduplication(tmp_path: Path) -> None:
    db = DatabaseClient(local_path=tmp_path / "local_db.json", use_supabase=False)
    db.record_used_topic("The Antikythera Mechanism", "medium", "all")
    assert "The Antikythera Mechanism" in db.get_used_topics()

    assert not db.is_media_used("12345", "pixabay")
    db.record_used_media("12345", "pixabay", "en")
    assert db.is_media_used("12345", "pixabay")

    assert db.acquire_job_lock("lock1", "runA")
    assert not db.acquire_job_lock("lock1", "runB")
    db.release_job_lock("lock1")
    assert db.acquire_job_lock("lock1", "runB")


def test_sentence_safe_chunking() -> None:
    long_text = " ".join(["Ancient stone monoliths stood silent for millennia." for _ in range(120)])
    chunks = _split_text_sentence_safe(long_text, max_chars=2400)
    assert len(chunks) >= 3
    assert all(len(c) <= 2400 for c in chunks)
