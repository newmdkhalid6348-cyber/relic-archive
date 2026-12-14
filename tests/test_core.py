"""Unit tests for Relic Archive core logic, prime-time schedule, uniqueness, and safe-zone rendering."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from engine.config import (
    FORMAT_SPECS,
    compute_prime_publish_time_utc,
    compute_publish_time_utc,
    get_channels,
    resolve_alternating_long_format,
    resolve_font_for_language,
    resolve_slot_and_mode,
)
from engine.db import DatabaseClient
from engine.history import HistoryManager
from engine.media_fetcher import sanitize_flux_prompt
from engine.publisher import Publisher
from engine.script_generator import ScriptGenerator
from engine.voice_synthesizer import (
    TimedScene,
    _group_boundaries,
    _split_text_sentence_safe,
    _write_ass_subtitles,
    fit_text_to_safe_box,
)


def test_seven_channels_configured() -> None:
    all_ch = get_channels("all")
    assert len(all_ch) == 7
    assert len(get_channels("asia")) == 2
    assert len(get_channels("west")) == 5
    langs = {c["language"] for c in all_ch}
    assert langs == {"en", "es", "de", "fr", "pt", "ja", "ko"}
    for ch in all_ch:
        assert set(ch["prime_schedule_bdt"].keys()) == {"short_1", "short_2", "long", "short_3"}


def test_country_prime_time_six_hour_early_conversion() -> None:
    channels = {c["language"]: c for c in get_channels("all")}
    # Japanese short_1: Render 21:40 UTC (03:40 BDT) -> Publish 03:40 UTC (09:40 BDT)
    now_ja = datetime(2026, 12, 13, 21, 40, tzinfo=timezone.utc)
    pub_ja = compute_prime_publish_time_utc(channels["ja"], "short_1", now_utc=now_ja)
    assert pub_ja == datetime(2026, 12, 14, 3, 40, tzinfo=timezone.utc)

    # German long: Render 13:40 UTC (19:40 BDT) -> Publish 19:40 UTC (01:40 BDT)
    now_de = datetime(2026, 12, 14, 13, 40, tzinfo=timezone.utc)
    pub_de = compute_prime_publish_time_utc(channels["de"], "long", now_utc=now_de)
    assert pub_de == datetime(2026, 12, 14, 19, 40, tzinfo=timezone.utc)


def test_alternating_long_video_rotation_by_bdt_day() -> None:
    # BDT weekdays: Sat(5), Mon(0), Wed(2), Fri(4) -> medium (8-12m)
    # BDT weekdays: Sun(6), Tue(1), Thu(3) -> deep_dive (30-40m)
    assert resolve_alternating_long_format(datetime(2026, 12, 12, 11, 40, tzinfo=timezone.utc)) == "medium"     # Sat BDT
    assert resolve_alternating_long_format(datetime(2026, 12, 13, 11, 40, tzinfo=timezone.utc)) == "deep_dive"  # Sun BDT
    assert resolve_alternating_long_format(datetime(2026, 12, 14, 11, 40, tzinfo=timezone.utc)) == "medium"     # Mon BDT
    assert resolve_alternating_long_format(datetime(2026, 12, 15, 11, 40, tzinfo=timezone.utc)) == "deep_dive"  # Tue BDT
    assert resolve_alternating_long_format(datetime(2026, 12, 16, 11, 40, tzinfo=timezone.utc)) == "medium"     # Wed BDT
    assert resolve_alternating_long_format(datetime(2026, 12, 17, 11, 40, tzinfo=timezone.utc)) == "deep_dive"  # Thu BDT
    assert resolve_alternating_long_format(datetime(2026, 12, 18, 11, 40, tzinfo=timezone.utc)) == "medium"     # Fri BDT


def test_legacy_slot_and_mode_resolution() -> None:
    assert resolve_slot_and_mode("auto", "auto", datetime(2026, 12, 14, 0, 23, tzinfo=timezone.utc)) == (
        "asia_shorts",
        "short",
        "asia",
    )
    channels = {c["language"]: c for c in get_channels("all")}
    # Slot long on Monday BDT target (2026-12-14 17:40 BDT = 11:40 UTC) -> medium
    slot, mode, _ = resolve_slot_and_mode(
        "auto",
        "all",
        datetime(2026, 12, 14, 5, 40, tzinfo=timezone.utc),
        slot_arg="long",
        channel=channels["ja"],
    )
    assert (slot, mode) == ("long", "medium")


def test_font_resolution_and_prompt_sanitization() -> None:
    assert resolve_font_for_language("en")
    assert resolve_font_for_language("ja")
    assert resolve_font_for_language("ko")

    sanitized = sanitize_flux_prompt("Ancient temple with real human face and watermark logo")
    assert "watermark" not in sanitized.lower().split("no watermarks")[0]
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


def test_history_uniqueness_and_series_progression(tmp_path: Path) -> None:
    hist = HistoryManager(history_path=tmp_path / "history.json")
    s1, ep1, _ = hist.get_next_series_episode("en", "Gobekli Tepe")
    assert ep1 == 1

    scenes = [{"narration": "Subterranean pillars carved twelve thousand years ago.", "visual_prompt": "stone"}]
    hist.record_entry(
        language="en",
        slot_type="short_1",
        format_type="short",
        topic="Gobekli Tepe Underground Pillars",
        title="The Buried Pillars of Gobekli Tepe (Part 1/5)",
        description="Ancient builders sealed these T-shaped monoliths intentionally.",
        hashtags=["#GobekliTepe", "#LostCivilizations", "#AncientMysteries"],
        scenes=scenes,
        publish_date_bdt="2026-12-13",
        publish_at_utc="2026-12-13T17:40:00+00:00",
        youtube_video_id="yt123",
        facebook_video_id="fb123",
        series_id=s1,
        episode_num=1,
    )

    # Reject >65% similar title/topic/hashtags
    ok_topic, _ = hist.is_topic_unique("Gobekli Tepe Underground Pillars")
    assert not ok_topic
    ok_content, reason = hist.check_content_uniqueness(
        language="en",
        title="The Buried Pillars of Gobekli Tepe (Part 1/5)",
        description="Ancient builders sealed these T-shaped monoliths intentionally.",
        hashtags=["#GobekliTepe", "#LostCivilizations", "#AncientMysteries"],
        scenes=scenes,
    )
    assert not ok_content
    assert reason

    # Episode advances cleanly
    s2, ep2, _ = hist.get_next_series_episode("en")
    assert s2 == s1
    assert ep2 == 2


def test_sentence_safe_chunking_and_80pct_safe_box(tmp_path: Path) -> None:
    long_text = " ".join(["Ancient stone monoliths stood silent for millennia." for _ in range(120)])
    chunks = _split_text_sentence_safe(long_text, max_chars=2400)
    assert len(chunks) >= 3
    assert all(len(c) <= 2400 for c in chunks)

    # Extremely long unbreakable string must dynamically downscale font size
    wrapped, eff_fs = fit_text_to_safe_box(
        "SUPERCALIFRAGILISTICEXPIALIDOCIOUSARCHAEOLOGICALDISCOVERY",
        "en",
        base_font_size=66,
        max_box_px=765,
        max_lines=2,
    )
    assert eff_fs < 66
    assert wrapped

    bounds = [
        (0.0, 0.3, "Vinte"),
        (0.3, 0.2, "e"),
        (0.5, 0.4, "quatro"),
        (0.9, 0.5, "cavernas"),
        (1.4, 0.6, "gigantescas"),
    ]
    groups = _group_boundaries(bounds, is_portrait=True, language="pt")
    assert all(len(txt) <= 30 for _, _, txt in groups)

    ass_file = tmp_path / "test.ass"
    scenes = [TimedScene(0, "Vinte e quatro cavernas gigantescas", "temple", 0.0, 2.2)]
    _write_ass_subtitles(ass_file, bounds, scenes, 1080, 1920, "pt")
    content = ass_file.read_text(encoding="utf-8")
    assert ",100,215,540,1" in content
    assert "WrapStyle: 0" in content


def test_longform_chapter_expansion_guarantees_min_words(tmp_path: Path) -> None:
    db = DatabaseClient(local_path=tmp_path / "local_db.json", use_supabase=False)
    hist = HistoryManager(history_path=tmp_path / "history.json")
    sg = ScriptGenerator.__new__(ScriptGenerator)
    sg.db = db
    sg.history = hist

    call_count = {"n": 0}

    def fake_json(prompt: str):
        call_count["n"] += 1
        if "chapters" in prompt and "Return JSON only" in prompt and "scenes" not in prompt:
            return {
                "title": "Mystery of Gobekli Tepe",
                "thumbnail_text": "BURIED TEMPLE",
                "description": "Deep documentary",
                "hashtags": ["#GobekliTepe", "#AncientSite"],
                "tags": ["history"],
                "sfx_mood": "space",
                "chapters": [{"chapter_title": f"Ch {i}", "focus": "clues"} for i in range(1, 5)],
            }
        scene_text = " ".join(["Ancient megalithic stone pillars carved before pottery existed."] * 7)
        return {"scenes": [{"narration": scene_text, "visual_prompt": "ancient temple"} for _ in range(5)]}

    sg._generate_json = fake_json  # type: ignore[method-assign]
    ch = get_channels("all")[0]
    res = sg.generate_localized_script("Gobekli Tepe", ch, "medium")
    word_count = ScriptGenerator._estimate_spoken_words(res["scenes"], "en")
    assert word_count >= FORMAT_SPECS["medium"].min_words
    assert call_count["n"] > 5


def test_publisher_youtube_quota_exceeded_still_completes_facebook(tmp_path: Path) -> None:
    pub = Publisher()
    pub.jitter_max_sec = 0
    fake_vid = tmp_path / "test.mp4"
    fake_vid.write_bytes(b"mp4")
    ch = get_channels("all")[0]

    with patch.object(pub, "publish_youtube", side_effect=RuntimeError("403 quotaExceeded")), patch.object(
        pub,
        "publish_facebook",
        return_value={"status": "scheduled", "video_id": "fb_999", "url": "https://www.facebook.com/reel/fb_999"},
    ) as mock_fb:
        res = pub.publish_for_channel(
            channel=ch,
            video_path=fake_vid,
            thumbnail_path=None,
            title="Test",
            description="Desc",
            tags=["relic"],
            publish_at_utc=datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc),
            format_type="short",
            platform_override="all",
        )
    assert res["youtube"]["status"] == "quota_exceeded"
    assert res["facebook"]["status"] == "scheduled"
    assert mock_fb.called


def test_gemini_fallback_on_503_recovers(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    db = DatabaseClient(local_path=tmp_path / "local_db.json", use_supabase=False)
    hist = HistoryManager(history_path=tmp_path / "history.json")
    sg = ScriptGenerator(db, history=hist)

    calls = []

    class FakeResp:
        text = '{"topic": "Ancient Bagdad Battery", "angle": "electrolytic relic"}'

    class FakeModels:
        def generate_content(self, model, contents, config):
            calls.append(model)
            if model == "gemini-3.5-flash":
                raise RuntimeError("503 UNAVAILABLE")
            return FakeResp()

    sg.client = type("FakeClient", (), {"models": FakeModels()})()  # type: ignore[assignment]
    with patch("engine.script_generator.time.sleep"):
        out = sg._generate_json("Pick topic")
    assert out["topic"] == "Ancient Bagdad Battery"
    assert calls == ["gemini-3.5-flash", "gemini-3.5-flash-lite"]


def test_facebook_reel_fallback_to_resumable_video(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FB_PAGE_ID", "123456")
    monkeypatch.setenv("FB_PAGE_ACCESS_TOKEN", "fb-tok")
    pub = Publisher()
    pub.jitter_max_sec = 0
    fake_vid = tmp_path / "short.mp4"
    fake_vid.write_bytes(b"mp4bytes")
    ch = get_channels("all")[0]

    with patch.object(pub, "_publish_fb_reel", side_effect=RuntimeError("FB rupload 400")), patch.object(
        pub,
        "_publish_fb_resumable_video",
        return_value={"status": "scheduled", "video_id": "fb_fallback_1", "url": "https://www.facebook.com/123456/videos/fb_fallback_1"},
    ) as mock_resumable:
        res = pub.publish_facebook(
            channel=ch,
            video_path=fake_vid,
            title="Test Short",
            description="Desc",
            publish_at_utc=datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc),
            format_type="short",
        )
    assert res["status"] == "scheduled"
    assert res["video_id"] == "fb_fallback_1"
    assert mock_resumable.called


def test_gemini_list_response_coerced_to_scenes_dict() -> None:
    arr = [
        {"narration": "Scene one narration.", "visual_prompt": "ancient stone"},
        {"narration": "Scene two narration.", "visual_prompt": "golden seal"},
    ]
    coerced = ScriptGenerator._coerce_json_dict(arr)
    assert isinstance(coerced, dict)
    assert len(coerced["scenes"]) == 2
    single = ScriptGenerator._coerce_json_dict([{"topic": "Nan Madol", "angle": "basalt city"}])
    assert single["topic"] == "Nan Madol"


def test_gemini_daily_exhausted_models_skipped_and_cloudflare_fallback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "cf-acc")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf-tok")
    db = DatabaseClient(local_path=tmp_path / "local_db.json", use_supabase=False)
    hist = HistoryManager(history_path=tmp_path / "history.json")
    sg = ScriptGenerator(db, history=hist)

    attempted = []

    class AlwaysQuotaModels:
        def generate_content(self, model, contents, config):
            attempted.append(model)
            raise RuntimeError(
                "429 RESOURCE_EXHAUSTED metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20 PerDay"
            )

    sg.client = type("FakeClient", (), {"models": AlwaysQuotaModels()})()  # type: ignore[assignment]

    fake_cf_resp = type(
        "Resp",
        (),
        {
            "status_code": 200,
            "json": staticmethod(
                lambda: {"result": {"response": '{"topic": "Derinkuyu Underground City", "angle": "hidden shafts"}'}}
            ),
        },
    )()

    with patch("engine.script_generator.requests.post", return_value=fake_cf_resp) as mock_post:
        out = sg._generate_json("Pick topic")
        assert out["topic"] == "Derinkuyu Underground City"
        assert mock_post.called
        # Each model tried at most once (daily-exhausted skips round 2), and second call skips all cached models
        first_call_count = len(attempted)
        assert first_call_count == len([sg.model] + [m for m in sg.fallback_models if m != sg.model])
        attempted.clear()
        out2 = sg._generate_json("Pick another")
        assert out2["topic"] == "Derinkuyu Underground City"
        assert attempted == []



