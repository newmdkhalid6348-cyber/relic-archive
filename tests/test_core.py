"""Unit tests for Relic Archive core logic."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from engine.config import (
    FORMAT_SPECS,
    compute_publish_time_utc,
    get_channels,
    resolve_font_for_language,
    resolve_slot_and_mode,
)
from engine.db import DatabaseClient
from engine.media_fetcher import sanitize_flux_prompt
from engine.script_generator import ScriptGenerator
from engine.voice_synthesizer import (
    TimedScene,
    _group_boundaries,
    _split_text_sentence_safe,
    _write_ass_subtitles,
)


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


def test_shorts_subtitles_safe_zone_and_grouping(tmp_path: Path) -> None:
    bounds = [
        (0.0, 0.3, "Vinte"),
        (0.3, 0.2, "e"),
        (0.5, 0.4, "quatro"),
        (0.9, 0.5, "cavernas"),
        (1.4, 0.6, "gigantescas"),
    ]
    groups = _group_boundaries(bounds, is_portrait=True, language="pt")
    assert all(len(txt) <= 32 for _, _, txt in groups)

    ass_file = tmp_path / "test.ass"
    scenes = [TimedScene(0, "Vinte e quatro cavernas gigantescas", "temple", 0.0, 2.2)]
    _write_ass_subtitles(ass_file, bounds, scenes, 1080, 1920, "pt")
    content = ass_file.read_text(encoding="utf-8")
    assert ",100,215,540,1" in content
    assert "WrapStyle: 0" in content


def test_longform_chapter_expansion_guarantees_min_words(tmp_path: Path) -> None:
    db = DatabaseClient(local_path=tmp_path / "local_db.json", use_supabase=False)
    sg = ScriptGenerator.__new__(ScriptGenerator)
    sg.db = db

    call_count = {"n": 0}

    def fake_json(prompt: str):
        call_count["n"] += 1
        if "chapters" in prompt and "Return JSON only" in prompt and "scenes" not in prompt:
            return {
                "title": "Mystery of Göbekli Tepe",
                "thumbnail_text": "BURIED TEMPLE",
                "description": "Deep documentary",
                "tags": ["history"],
                "sfx_mood": "space",
                "chapters": [{"chapter_title": f"Ch {i}", "focus": "clues"} for i in range(1, 5)],
            }
        # Deliberately return ~280 words per chapter (< 350) so auto-expansion triggers
        scene_text = " ".join(["Ancient megalithic stone pillars carved before pottery existed."] * 7)
        return {"scenes": [{"narration": scene_text, "visual_prompt": "ancient temple"} for _ in range(5)]}

    sg._generate_json = fake_json  # type: ignore[method-assign]
    ch = get_channels("all")[0]
    res = sg.generate_localized_script("Göbekli Tepe", ch, "medium")
    word_count = ScriptGenerator._estimate_spoken_words(res["scenes"], "en")
    assert word_count >= FORMAT_SPECS["medium"].min_words
    assert call_count["n"] > 5


