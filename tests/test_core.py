"""Unit tests for Relic Archive core logic, prime-time schedule, uniqueness, and safe-zone rendering."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from engine.comments_queue import (
    _facebook_already_commented,
    _post_facebook_comment,
    _youtube_already_commented,
    build_smart_first_comment,
    clean_localized_topic,
    enqueue_pending_comment,
    load_pending_comments,
    process_pending_comments,
)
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
from engine.media_fetcher import (
    build_inanimate_stock_queries,
    is_clean_inanimate_hit,
    sanitize_flux_prompt,
)
from engine.playlists import (
    add_video_to_master_playlist,
    get_cached_playlist_url,
    load_playlists_cache,
)
from engine.publisher import (
    Publisher,
    sanitize_facebook_reel_caption,
    sanitize_youtube_title,
    strip_video_chapters,
)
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
        assert set(ch["prime_schedule_local"].keys()) == {"short_1", "short_2", "long"}
        for hhmm in ch["prime_schedule_local"].values():
            hh, mm = (int(x) for x in hhmm.split(":"))
            assert 8 <= hh < 22, f"{ch['language']} slot {hhmm} outside 08:00-22:00"
        assert ch.get("iana_timezone")


def test_country_prime_time_six_hour_early_conversion() -> None:
    channels = {c["language"]: c for c in get_channels("all")}
    # Japanese short_1: Render 19:00 UTC (01:00 AM BDT) -> Publish 08:30 Asia/Tokyo = 23:30 UTC (4.5h buffer)
    now_ja = datetime(2026, 12, 20, 19, 0, tzinfo=timezone.utc)
    pub_ja = compute_prime_publish_time_utc(channels["ja"], "short_1", now_utc=now_ja)
    assert pub_ja == datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc)

    # US/EN short_1: winter EST (UTC-5) 09:00 = 14:00 UTC vs summer EDT (UTC-4) 09:00 = 13:00 UTC (auto-DST!)
    pub_en_winter = compute_prime_publish_time_utc(
        channels["en"], "short_1", now_utc=datetime(2026, 12, 20, 1, 30, tzinfo=timezone.utc)
    )
    assert pub_en_winter == datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)

    pub_en_summer = compute_prime_publish_time_utc(
        channels["en"], "short_1", now_utc=datetime(2026, 7, 15, 1, 30, tzinfo=timezone.utc)
    )
    assert pub_en_summer == datetime(2026, 7, 15, 13, 0, tzinfo=timezone.utc)

    # German long: winter CET (UTC+1) 19:30 = 18:30 UTC
    now_de = datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc)
    pub_de = compute_prime_publish_time_utc(channels["de"], "long", now_utc=now_de)
    assert pub_de == datetime(2026, 12, 20, 18, 30, tzinfo=timezone.utc)

    # Near-term slot within <=35m rolls safely to next day
    pub_jp_s2 = compute_prime_publish_time_utc(
        channels["ja"], "short_2", now_utc=datetime(2026, 12, 20, 4, 10, tzinfo=timezone.utc)
    )
    assert pub_jp_s2 == datetime(2026, 12, 21, 4, 30, tzinfo=timezone.utc)

    # Short duration locked to 40-80s (natural pace, no clipping or >=60s drop)
    assert FORMAT_SPECS["short"].min_duration == 40
    assert FORMAT_SPECS["short"].max_duration == 80


def test_alternating_long_video_rotation_by_bdt_day() -> None:
    # Strict day-by-day alternation using BDT date ordinal parity (never 2 days in a row)
    # 2026-12-27 BDT (odd) -> deep_dive, 2026-12-28 BDT (even) -> medium, etc.
    seq = [
        resolve_alternating_long_format(datetime(2026, 12, d, 11, 40, tzinfo=timezone.utc))
        for d in range(26, 32)
    ]
    seq.append(resolve_alternating_long_format(datetime(2027, 1, 1, 11, 40, tzinfo=timezone.utc)))
    assert seq == ["medium", "deep_dive", "medium", "deep_dive", "medium", "deep_dive", "medium"]
    # Verify Dec 31 -> Jan 1 boundary also alternates cleanly
    assert seq[-2] != seq[-1]


def test_legacy_slot_and_mode_resolution() -> None:
    assert resolve_slot_and_mode("auto", "auto", datetime(2026, 12, 14, 0, 23, tzinfo=timezone.utc)) == (
        "asia_shorts",
        "short",
        "asia",
    )
    channels = {c["language"]: c for c in get_channels("all")}
    # Slot long on 2026-12-14 BDT (even ordinal -> medium)
    slot, mode, _ = resolve_slot_and_mode(
        "auto",
        "all",
        datetime(2026, 12, 14, 6, 30, tzinfo=timezone.utc),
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


def test_strict_no_human_visual_filter_and_queries() -> None:
    assert not is_clean_inanimate_hit({"tags": "ancient temple, woman standing", "url": "https://ex/1"})
    assert not is_clean_inanimate_hit({"alt": "Portrait closeup eyes", "tags": "history"})
    assert not is_clean_inanimate_hit({"title": "Man in hoodie holding artifact", "tags": "relic"})
    assert not is_clean_inanimate_hit({"tags": "gold coins", "url": "https://cdn/human-face.jpg"})
    assert is_clean_inanimate_hit({"tags": "ancient stone ruins, pyramid, golden artifact", "alt": "Subterranean temple"})

    queries = build_inanimate_stock_queries("person face human web titan ancient bronze gears")
    joined = " ".join(queries).lower()
    for bad in ("person", "face", "human", "web", "titan"):
        assert bad not in joined.split()
    assert "ancient stone ruins architecture" in queries

    prompt = sanitize_flux_prompt("Ancient relic with human portrait and watermark")
    assert "strictly no humans, no people, no faces, no portraits, no women, no men" in prompt


def test_clean_titles_no_chapters_and_clean_fb_reel_captions() -> None:
    yt_short = sanitize_youtube_title(
        "The Impossible Stone Vault https://evil.example.com/watch Hidden Forever Inside Earth",
        "short",
    )
    assert "http" not in yt_short.lower()
    assert len(yt_short) <= 70
    assert "#Shorts" in yt_short

    yt_long = sanitize_youtube_title(
        "https://youtube.com/watch?v=123 Unsolved Megalithic Cavern Mystery Discovered Deep Underground",
        "deep_dive",
    )
    assert "http" not in yt_long.lower()
    assert len(yt_long) <= 70

    desc = strip_video_chapters("00:00 Intro\n04:15 Second Clue\nDeep mystery description.\n#Relic")
    assert "00:00" not in desc
    assert "04:15" not in desc
    assert "Deep mystery description." in desc

    fb_cap = sanitize_facebook_reel_caption(
        "Secret Vault (Part 3/5)",
        "🎬 Watch here: https://www.facebook.com/123/videos/999\n\nThis sealed vault defied every tool known to archaeologists.\nSecond sentence here.\n#AncientVault #Peru #Archaeology #LostHistory",
    )
    assert "http" not in fb_cap.lower()
    assert "facebook.com" not in fb_cap.lower()
    parts = [p.strip() for p in fb_cap.split("\n\n") if p.strip()]
    assert len(parts) == 3
    assert "#" not in parts[0]
    assert "#" not in parts[1]
    assert parts[2].count("#") == 4


def test_master_playlist_creation_and_cache_reuse(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("YOUTUBE_PLAYLIST_ID", raising=False)
    cache_path = tmp_path / "playlists_cache.json"
    ch = get_channels("all")[0]
    created_calls = {"pl": 0, "item": 0}

    class FakeExec:
        def __init__(self, data):
            self._data = data

        def execute(self):
            return self._data

    class FakePlaylists:
        def list(self, **kwargs):
            return FakeExec({"items": []})

        def insert(self, **kwargs):
            created_calls["pl"] += 1
            return FakeExec({"id": "PL_MASTER_001"})

    class FakePlaylistItems:
        def insert(self, **kwargs):
            created_calls["item"] += 1
            return FakeExec({"id": "PLI_1"})

    fake_yt = type(
        "FakeYT",
        (),
        {"playlists": lambda self: FakePlaylists(), "playlistItems": lambda self: FakePlaylistItems()},
    )()

    res1 = add_video_to_master_playlist(fake_yt, ch, "vid_1", cache_path=cache_path)
    res2 = add_video_to_master_playlist(fake_yt, ch, "vid_2", cache_path=cache_path)
    assert res1 and res1["playlist_id"] == "PL_MASTER_001"
    assert res2 and res2["playlist_id"] == "PL_MASTER_001"
    assert created_calls["pl"] == 1
    assert created_calls["item"] == 2
    cache = load_playlists_cache(cache_path)
    assert cache["en"]["url"] == "https://www.youtube.com/playlist?list=PL_MASTER_001"


def test_smart_first_comment_queue_lifecycle_and_alerts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("engine.comments_queue.ENABLE_YOUTUBE_AUTO_COMMENT", True)
    queue_path = tmp_path / "pending_comments.json"
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot-secret")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "99999")
    pub_time = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)

    # YouTube Shorts must NEVER be queued
    assert not enqueue_pending_comment(
        platform="youtube",
        language="en",
        video_id="yt_short_1",
        publish_at_utc=pub_time.isoformat(),
        topic="Antikythera",
        format_type="short",
        queue_path=queue_path,
    )

    # YouTube Long keeps internal playlist URL; Facebook Reel/Long has NO external URL
    assert enqueue_pending_comment(
        platform="youtube",
        language="en",
        video_id="yt_long_1",
        publish_at_utc=pub_time.isoformat(),
        topic="Nan Madol",
        format_type="medium",
        playlist_url="https://www.youtube.com/playlist?list=PL_123",
        queue_path=queue_path,
    )
    assert enqueue_pending_comment(
        platform="facebook",
        language="es",
        video_id="fb_reel_1",
        publish_at_utc=pub_time.isoformat(),
        topic="Nan Madol",
        format_type="short",
        queue_path=queue_path,
    )
    fb_text = build_smart_first_comment("facebook", "es", "Nan Madol")
    assert "http" not in fb_text.lower()
    assert "youtube" not in fb_text.lower()

    items = load_pending_comments(queue_path)
    assert len(items) == 2
    assert set(items[0].keys()) == {"id", "platform", "lang", "video_id", "publish_at_utc", "comment_text", "retry_count"}

    # Before +2 min: stays waiting
    s_wait = process_pending_comments(queue_path=queue_path, now_utc=datetime(2026, 12, 15, 12, 1, tzinfo=timezone.utc))
    assert s_wait["waiting"] == 2
    assert s_wait["posted"] == 0

    # At +3 min: YT posts successfully, FB gets (#200) permission error -> Telegram alert & removed
    alerts = []
    with patch("engine.comments_queue._post_youtube_comment") as mock_yt, patch(
        "engine.comments_queue._post_facebook_comment",
        side_effect=RuntimeError("(#200) pages_manage_engagement missing"),
    ), patch("engine.comments_queue.send_telegram_alert", side_effect=lambda m: alerts.append(m)):
        s_run = process_pending_comments(queue_path=queue_path, now_utc=datetime(2026, 12, 15, 12, 3, tzinfo=timezone.utc))

    assert mock_yt.called
    assert s_run["posted"] == 1
    assert s_run["removed"] == 1
    assert len(alerts) == 1
    assert "fb_reel_1" in alerts[0]
    assert load_pending_comments(queue_path) == []

    # Second permission error within 7 days on same platform must NOT spam Telegram,
    # and YouTube 'insufficient authentication scopes' is caught & silenced cleanly after 1 alert.
    assert enqueue_pending_comment(
        platform="facebook",
        language="pt",
        video_id="fb_reel_2",
        publish_at_utc=pub_time.isoformat(),
        topic="Gobekli",
        format_type="short",
        queue_path=queue_path,
    )
    assert enqueue_pending_comment(
        platform="youtube",
        language="pt",
        video_id="yt_long_2",
        publish_at_utc=pub_time.isoformat(),
        topic="Gobekli",
        format_type="medium",
        queue_path=queue_path,
    )
    with patch(
        "engine.comments_queue._post_youtube_comment",
        side_effect=RuntimeError('403 "Request had insufficient authentication scopes."'),
    ), patch(
        "engine.comments_queue._post_facebook_comment",
        side_effect=RuntimeError("(#200) pages_read_user_content,pages_manage_engagement"),
    ), patch("engine.comments_queue.send_telegram_alert", side_effect=lambda m: alerts.append(m)):
        s_run2 = process_pending_comments(queue_path=queue_path, now_utc=datetime(2026, 12, 15, 13, 0, tzinfo=timezone.utc))

    assert s_run2["removed"] == 2
    assert len(alerts) == 2  # Only +1 for YouTube; Facebook stays silent!
    assert "yt_long_2" in alerts[1]
    assert load_pending_comments(queue_path) == []


def test_prepost_duplicate_checks_localized_topic_and_playlist_env(tmp_path: Path, monkeypatch) -> None:
    assert clean_localized_topic("El Misterio de Yonaguni (Parte 2/5) #Shorts") == "El Misterio de Yonaguni"
    assert clean_localized_topic("失われた古代都市の謎 (第1話/全5回)") == "失われた古代都市の謎"

    # Pre-post YouTube duplicate check
    class FakeExec:
        def __init__(self, data):
            self._data = data

        def execute(self):
            return self._data

    class FakeCT:
        def list(self, **kwargs):
            return FakeExec({"items": [{"snippet": {"topLevelComment": {"snippet": {"authorChannelId": {"value": "UC_ME"}}}}}]})

    fake_yt = type("FakeYT", (), {"commentThreads": lambda self: FakeCT()})()
    assert _youtube_already_commented(fake_yt, "UC_ME", "vid_123")
    assert not _youtube_already_commented(fake_yt, "UC_OTHER", "vid_123")

    # Pre-post Facebook duplicate check skips POST
    monkeypatch.setenv("FB_PAGE_ID_ES", "PAGE_ES_1")
    monkeypatch.setenv("FB_PAGE_ACCESS_TOKEN_ES", "fb-tok-es")
    ch_es = [c for c in get_channels("all") if c["language"] == "es"][0]
    fake_get = type("Resp", (), {"ok": True, "json": staticmethod(lambda: {"data": [{"id": "c1", "from": {"id": "PAGE_ES_1"}}]})})()
    with patch("engine.comments_queue.requests.get", return_value=fake_get), patch(
        "engine.comments_queue.requests.post"
    ) as mock_post:
        assert _facebook_already_commented("PAGE_ES_1", "fb-tok-es", "fb_vid_1")
        _post_facebook_comment(ch_es, "fb_vid_1", "Hola")
        assert not mock_post.called

    # Playlist env lookup works even when cache file does not exist
    monkeypatch.setenv("YOUTUBE_PLAYLIST_ID_DE", "PL_DE_ENV")
    assert get_cached_playlist_url("de", cache_path=tmp_path / "missing.json") == "https://www.youtube.com/playlist?list=PL_DE_ENV"


def test_private_or_scheduled_video_stays_pending_never_dropped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("engine.comments_queue.ENABLE_YOUTUBE_AUTO_COMMENT", True)
    queue_path = tmp_path / "pending_comments.json"
    pub_time = datetime(2026, 12, 17, 1, 0, tzinfo=timezone.utc)
    assert enqueue_pending_comment(
        platform="youtube",
        language="ko",
        video_id="yt_sched_ko",
        publish_at_utc=pub_time.isoformat(),
        topic="Tayos Caves",
        format_type="medium",
        queue_path=queue_path,
    )
    with patch(
        "engine.comments_queue._post_youtube_comment",
        side_effect=RuntimeError("Video yt_sched_ko still private — keep pending"),
    ):
        stats = process_pending_comments(queue_path=queue_path, now_utc=datetime(2026, 12, 17, 1, 10, tzinfo=timezone.utc))
    assert stats["waiting"] == 1
    assert stats["removed"] == 0
    assert len(load_pending_comments(queue_path)) == 1


def test_rolling_24h_short_cap_4h_gap_and_lowres_filter(tmp_path: Path) -> None:
    hist = HistoryManager(history_path=tmp_path / "history.json")
    for idx, hr in enumerate((1, 7, 13)):
        hist.record_entry(
            language="en",
            slot_type=f"short_{idx + 1}",
            format_type="short",
            topic=f"Topic {idx}",
            title=f"Title {idx}",
            description="Desc",
            hashtags=["#Tag"],
            scenes=[{"narration": f"Scene {idx}", "visual_prompt": "stone"}],
            publish_date_bdt="2026-12-18",
            publish_at_utc=f"2026-12-18T{hr:02d}:40:00+00:00",
        )
    # 4th short attempted at 15:00 (< 4h after 13:40 AND would be 4th in rolling 24h)
    adjusted = hist.enforce_short_rolling_cap_and_gap(
        "en", datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc), min_gap_hours=4.0, max_per_24h=3
    )
    assert adjusted >= datetime(2026, 12, 19, 1, 45, tzinfo=timezone.utc)
    assert len(hist.get_recent_titles("en")) == 3

    # Low-resolution stock photo rejected
    assert not is_clean_inanimate_hit({"tags": "ancient temple", "imageWidth": 640, "imageHeight": 480})
    assert is_clean_inanimate_hit({"tags": "ancient temple", "imageWidth": 1920, "imageHeight": 1080})


def test_viral_pop_subtitles_gold_numbers_and_whoosh_sfx(tmp_path: Path) -> None:
    from engine.audio_mixer import _ensure_procedural_sfx

    bounds = [
        (0.0, 0.3, "12000"),
        (0.3, 0.2, "years"),
        (0.5, 0.3, "ago"),
        (0.8, 0.3, "stone"),
        (1.1, 0.3, "boxes"),
        (1.4, 0.3, "stood"),
    ]
    groups = _group_boundaries(bounds, is_portrait=True, language="en")
    # Portrait shorts split into punchy <=3 word chunks
    assert all(len(txt.split()) <= 3 for _, _, txt in groups)

    ass_file = tmp_path / "pop.ass"
    scenes = [TimedScene(0, "12000 years ago stone boxes stood", "temple", 0.0, 2.0, fact_badge="12,000 YEARS")]
    _write_ass_subtitles(ass_file, bounds, scenes, 1080, 1920, "en")
    ass_txt = ass_file.read_text(encoding="utf-8")
    assert "&H0037AFD4&" in ass_txt  # Gold numeric highlight
    assert "\\fscx92\\fscy92" in ass_txt  # Pop-in animation

    whoosh_path = _ensure_procedural_sfx("whoosh")
    assert whoosh_path.exists()
    assert whoosh_path.stat().st_size > 1000


def test_sixty_fps_shorts_and_motion_hud_assets(tmp_path: Path) -> None:
    from engine.video_composer import _generate_motion_hud_assets, _ken_burns_expr

    assert FORMAT_SPECS["short"].fps == 60
    assert FORMAT_SPECS["medium"].fps == 30
    assert FORMAT_SPECS["deep_dive"].fps == 30

    expr_60 = _ken_burns_expr(0, 180, 1080, 1920, fps=60)
    assert "fps=60" in expr_60
    assert "0.0004" in expr_60

    frame_p, bar_p, bar_y = _generate_motion_hud_assets(tmp_path, 1080, 1920, is_portrait=True)
    assert frame_p.exists() and bar_p.exists()
    assert bar_y == 116


def test_facebook_reels_keeps_five_hashtags_and_zero_urls(tmp_path: Path) -> None:
    fb_cap = sanitize_facebook_reel_caption(
        "Ancient Paracas Circuits (Part 1/5)",
        "🎬 Watch here: https://www.youtube.com/watch?v=abc\n\nHidden deep in Peru lies a paradox.\n#Paracas #AncientTech #Arqueología #Arqueologia #Peru #ForbiddenHistory",
        language="en",
    )
    assert "http" not in fb_cap.lower()
    blocks = [b.strip() for b in fb_cap.split("\n\n") if b.strip()]
    assert len(blocks) == 3
    # Title NEVER contains hashtags
    assert "#" not in blocks[0]
    assert "Ancient Paracas Circuits (Part 1/5)" == blocks[0]
    # Body paragraph NEVER contains hashtags
    assert "#" not in blocks[1]
    # Bottom hashtag block has 4-5 unique accent-deduped hashtags
    for tag in ("#Paracas", "#AncientTech", "#Peru", "#ForbiddenHistory"):
        assert tag in blocks[2]
    assert blocks[2].lower().count("arqueolog") == 1

    # Script normalization always fills up to 5 viral localized hashtags
    db = DatabaseClient(local_path=tmp_path / "local_db.json", use_supabase=False)
    hist = HistoryManager(history_path=tmp_path / "history.json")
    sg = ScriptGenerator.__new__(ScriptGenerator)
    sg.db = db
    sg.history = hist
    ch_es = [c for c in get_channels("all") if c["language"] == "es"][0]
    norm = sg._normalize_script_payload(
        {"title": "Misterio", "description": "Texto", "hashtags": ["#Unico"], "scenes": [{"narration": "Hola", "visual_prompt": "stone"}]},
        ch_es,
        FORMAT_SPECS["short"],
    )
    assert len(norm["hashtags"]) == 5
    assert all(h in norm["description"] for h in norm["hashtags"])
    assert len(norm["tags"]) == 20

    # YouTube Shorts title smartly packs 4-5 hashtags <= 100 chars without chopping words
    yt_short_tags = sanitize_youtube_title(
        "Ancient Paracas Circuits Found in Peru (Part 1/5)",
        "short",
        hashtags=["#Paracas", "#AncientTech", "#Peru", "#LostHistory", "#Extra"],
    )
    assert len(yt_short_tags) <= 100
    assert "#Shorts" in yt_short_tags
    assert "#Paracas" in yt_short_tags
    assert yt_short_tags.count("#") >= 4

    # Facebook Reels keeps title clean (ZERO hashtags on Line 1, tags only in bottom block)
    assert "#" not in fb_cap.splitlines()[0]
    assert "#" in fb_cap.splitlines()[-1]

    # Non-English (ja) filters stray generic English tags and keeps native tags up to 20
    ch_ja = [c for c in get_channels("all") if c["language"] == "ja"][0]
    norm_ja = sg._normalize_script_payload(
        {
            "title": "失われた古代技術",
            "description": "詳細解説",
            "hashtags": ["#古代ミステリー", "#オーパーツ"],
            "tags": ["ancient mystery english only", "古代の超技術", "禁断の遺跡"],
            "scenes": [{"narration": "テスト", "visual_prompt": "stone"}],
        },
        ch_ja,
        FORMAT_SPECS["medium"],
    )
    assert len(norm_ja["tags"]) <= 20
    assert "ancient mystery english only" not in norm_ja["tags"]
    assert "古代の超技術" in norm_ja["tags"]


def test_unique_non_repeating_first_comments_across_consecutive_videos(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("engine.comments_queue.ENABLE_YOUTUBE_AUTO_COMMENT", True)
    queue_path = tmp_path / "pending_comments.json"
    pub_time = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

    # 1. Consecutive fallback comments for Facebook must use distinct sentence structures
    topics = ["Sacsayhuaman Stones", "Derinkuyu Tunnels", "Antikythera Gears", "Baalbek Trilithon"]
    for i, tp in enumerate(topics):
        assert enqueue_pending_comment(
            platform="facebook",
            language="en",
            video_id=f"fb_uniq_{i}",
            publish_at_utc=pub_time.isoformat(),
            topic=tp,
            format_type="short",
            queue_path=queue_path,
        )

    fb_comments = [q["comment_text"] for q in load_pending_comments(queue_path)]
    assert len(fb_comments) == 4
    # Strip topic names and verify 4 distinct opening patterns
    openings = {c[:24] for c in fb_comments}
    assert len(openings) == 4
    assert all("http" not in c.lower() for c in fb_comments)

    # 2. AI-generated custom_comment with accidental URL gets scrubbed & used on YT Long with playlist link
    assert enqueue_pending_comment(
        platform="youtube",
        language="es",
        video_id="yt_uniq_es",
        publish_at_utc=pub_time.isoformat(),
        topic="Ruinas de Copán",
        format_type="medium",
        playlist_url="https://www.youtube.com/playlist?list=PL_ES_1",
        queue_path=queue_path,
        custom_comment="¿Crees que los túneles acústicos de Copán fueron diseñados como cámara de resonancia? https://spam.example",
    )
    yt_item = [q for q in load_pending_comments(queue_path) if q["video_id"] == "yt_uniq_es"][0]
    assert "túneles acústicos de Copán" in yt_item["comment_text"]
    assert "spam.example" not in yt_item["comment_text"]
    assert "https://www.youtube.com/playlist?list=PL_ES_1" in yt_item["comment_text"]


def test_48h_catchup_scan_and_72h_auto_cleanup(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("engine.comments_queue.ENABLE_YOUTUBE_AUTO_COMMENT", True)
    queue_path = tmp_path / "pending_comments.json"
    hist_path = tmp_path / "history.json"
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)

    # Seed history.json:
    # 1) 10h old missed FB short + YT short (YT short must NEVER be caught up!)
    # 2) 30h old missed YT medium Long video (must be caught up!)
    # 3) 60h old missed FB video (>48h, must NOT be caught up!)
    hist_entries = [
        {
            "language": "en",
            "format_type": "short",
            "topic": "Baalbek Stones",
            "title": "Baalbek Enigma Part 1/5",
            "publish_at_utc": (now - timedelta(hours=10)).isoformat(),
            "youtube_video_id": "yt_short_ignore",
            "facebook_video_id": "fb_short_10h",
        },
        {
            "language": "fr",
            "format_type": "medium",
            "topic": "Gundestrup",
            "title": "Le mystère de Gundestrup",
            "publish_at_utc": (now - timedelta(hours=30)).isoformat(),
            "youtube_video_id": "yt_long_30h",
            "facebook_video_id": "",
        },
        {
            "language": "en",
            "format_type": "short",
            "topic": "Old Topic",
            "title": "Old Title",
            "publish_at_utc": (now - timedelta(hours=60)).isoformat(),
            "facebook_video_id": "fb_old_60h",
        },
    ]
    hist_path.write_text(json.dumps({"entries": hist_entries}), encoding="utf-8")

    # Seed one 73h-old queued item -> must be auto-cleaned at 72h
    assert enqueue_pending_comment(
        platform="facebook",
        language="de",
        video_id="fb_expired_73h",
        publish_at_utc=(now - timedelta(hours=73)).isoformat(),
        topic="Old Relic",
        format_type="short",
        queue_path=queue_path,
    )

    with patch("engine.comments_queue._post_youtube_comment") as mock_yt, patch(
        "engine.comments_queue._post_facebook_comment"
    ) as mock_fb:
        stats = process_pending_comments(queue_path=queue_path, now_utc=now, history_path=hist_path)

    assert stats["catchup_added"] == 2  # fb_short_10h + yt_long_30h (not yt_short_ignore, not fb_old_60h)
    assert stats["expired"] == 1  # fb_expired_73h cleaned at >= 72h
    assert stats["posted"] == 2
    assert mock_fb.called and mock_yt.called
    assert load_pending_comments(queue_path) == []

    # Second run at +5m must NOT re-enqueue already-done 10h/30h videos
    with patch("engine.comments_queue._post_youtube_comment") as mock_yt2, patch(
        "engine.comments_queue._post_facebook_comment"
    ) as mock_fb2:
        stats2 = process_pending_comments(
            queue_path=queue_path, now_utc=now + timedelta(minutes=5), history_path=hist_path
        )
    assert stats2["catchup_added"] == 0
    assert not mock_yt2.called and not mock_fb2.called


def test_strip_line1_caption_bug_and_db_comment_lock(tmp_path: Path) -> None:
    cap = sanitize_facebook_reel_caption(
        "Line 1: Hidden Gear Found in Egypt",
        "Line 2: Why did ancient builders seal this chamber?\n#Relic #AncientTech #Egypt #History #Mystery",
        language="en",
    )
    assert "Line 1:" not in cap
    assert "Line 2:" not in cap
    assert "Hidden Gear Found in Egypt" in cap.splitlines()[0]

    db = DatabaseClient(local_path=tmp_path / "local_db.json", use_supabase=False)
    assert not db.is_video_commented("youtube", "yt_lock_1")
    db.mark_video_commented("youtube", "yt_lock_1")
    assert db.is_video_commented("youtube", "yt_lock_1")


def test_hook_intro_stripping_and_thumbnail_anti_repetition(tmp_path: Path) -> None:
    from PIL import Image
    from engine.thumbnail_generator import THUMBNAIL_PRESETS, generate_thumbnail

    # 1. Generic intros stripped cleanly; Pattern Interrupt preserved
    s1 = ScriptGenerator._strip_generic_intro(
        "Welcome back! Today we will talk about a 12,000-year-old vault carved into solid granite."
    )
    assert not s1.lower().startswith(("welcome", "today we"))
    assert "12,000-year-old vault" in s1

    s_es = ScriptGenerator._strip_generic_intro(
        "Bienvenidos, hoy vamos a hablar sobre este reloj de bronce de 2.000 años."
    )
    assert not s_es.lower().startswith("bienvenidos")
    assert "2.000" in s_es

    # Direct curiosity hook untouched
    s_direct = ScriptGenerator._strip_generic_intro("Why did builders seal 20 granite vaults underground?")
    assert s_direct == "Why did builders seal 20 granite vaults underground?"

    # 2. Complementary thumbnail_text never copies title verbatim and stays <= 4 words
    comp = ScriptGenerator._ensure_complementary_thumbnail_text(
        "The Buried Vaults of Peru",
        "The Buried Vaults of Peru",
        "en",
        [{"fact_badge": "12,000 YEARS", "narration": "Test", "visual_prompt": "vault"}],
    )
    assert comp == "12,000 YEARS"
    assert len(comp.split()) <= 4

    comp_trim = ScriptGenerator._ensure_complementary_thumbnail_text(
        "Impossible Ancient Stone Secret Hidden Forever",
        "Completely Different Video Title",
        "en",
        [],
    )
    assert len(comp_trim.split()) <= 4

    # 3. Thumbnail presets rotate cleanly across designs, track history, and render 1920x1080 JPEGs
    assert len(THUMBNAIL_PRESETS) >= 4
    bg_calls = []
    hist_file = tmp_path / "recent_thumbnails.json"

    class DummyFetcher:
        def fetch_scene_image(self, prompt, out_path, width, height, language="en"):
            bg_calls.append(prompt)
            n = len(bg_calls)
            Image.new("RGB", (width, height), (20 + n * 15, 25 + n * 10, 30 + n * 12)).save(out_path)
            return out_path

    fetcher = DummyFetcher()
    bytes_list = []
    for idx in range(4):
        out_jpg = tmp_path / f"thumb_{idx}.jpg"
        generate_thumbnail(
            fetcher=fetcher,  # type: ignore[arg-type]
            visual_prompt="Glowing bronze astrolabe inside dark limestone vault",
            thumbnail_text="IT SHOULDN'T EXIST",
            brand_name="Relic Archive",
            language="en",
            out_path=out_jpg,
            variation_seed=idx,
            history_path=hist_file,
        )
        assert out_jpg.exists()
        with Image.open(out_jpg) as im:
            assert im.size == (1920, 1080)
        bytes_list.append(out_jpg.read_bytes())

    assert len(set(bytes_list)) == 4
    assert len(set(bg_calls)) == 4
    assert hist_file.exists()
    recorded = json.loads(hist_file.read_text(encoding="utf-8"))
    assert len(recorded) == 4
    # Exact same hook text MUST NOT repeat across consecutive thumbnails
    assert len({r["hook_text"] for r in recorded}) == 4


def test_localized_hashtags_block_english_leakage_and_fb_excludes_shorts(tmp_path: Path) -> None:
    db = DatabaseClient(local_path=tmp_path / "local_db.json", use_supabase=False)
    hist = HistoryManager(history_path=tmp_path / "history.json")
    sg = ScriptGenerator.__new__(ScriptGenerator)
    sg.db = db
    sg.history = hist

    # Non-English (ja, de, es) must strip English/spam tags like #AncientMysteries / #Shorts
    for lang_code in ("ja", "ko", "de", "es", "fr", "pt"):
        ch = [c for c in get_channels("all") if c["language"] == lang_code][0]
        norm = sg._normalize_script_payload(
            {
                "title": "Test Local Mystery",
                "description": "Local story text #AncientMysteries #LostCivilizations #Shorts #FYP",
                "hashtags": ["#AncientMysteries", "#LostCivilizations", "#Shorts", "#Viral"],
                "scenes": [{"narration": "Test opening hook line.", "visual_prompt": "ancient stone"}],
            },
            ch,
            FORMAT_SPECS["short"],
        )
        assert 4 <= len(norm["hashtags"]) <= 5
        lower_tags = {h.lower() for h in norm["hashtags"]}
        assert "#ancientmysteries" not in lower_tags
        assert "#lostcivilizations" not in lower_tags
        assert "#shorts" not in lower_tags
        assert "#viral" not in lower_tags
        if lang_code in {"ja", "ko"}:
            assert all(any(ord(c) > 127 for c in h) for h in norm["hashtags"])

    # Facebook Reels caption must exclude #Shorts, keep title clean, and place 4 niche hashtags at bottom
    fb_cap = sanitize_facebook_reel_caption(
        "Geheime Kammer entdeckt",
        "Kurze Beschreibung.\n#Shorts #AntikeRätsel #Archäologie #Megalithen #GeheimeGeschichte",
        language="de",
    )
    assert "#shorts" not in fb_cap.lower()
    assert "#AntikeRätsel" in fb_cap
    assert "#" not in fb_cap.splitlines()[0]
    assert fb_cap.splitlines()[-1].count("#") == 4


def test_youtube_metadata_angle_brackets_and_500char_tag_cap() -> None:
    from engine.publisher import _cap_youtube_tags, _sanitize_youtube_text

    assert "<" not in _sanitize_youtube_text("Mystery <Hidden> Relic > Now")
    assert ">" not in _sanitize_youtube_text("Mystery <Hidden> Relic > Now")

    yt_title = sanitize_youtube_title("Secret <Vault> of Ancient Peru > 12000", "medium")
    assert "<" not in yt_title and ">" not in yt_title
    assert len(yt_title) <= 100

    huge_tags = [f"very long archaeology keyword number {i} <bad>" for i in range(30)]
    capped = _cap_youtube_tags(huge_tags, max_total_chars=480, max_count=20)
    assert len(capped) <= 20
    assert all("<" not in t and ">" not in t for t in capped)
    total_cost = sum(len(t) + (2 if " " in t else 0) for t in capped) + max(0, len(capped) - 1)
    assert total_cost <= 480


def test_telegram_summary_chunks_and_plaintext_fallback(monkeypatch) -> None:
    from engine.pipeline import send_telegram_summary

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    calls = []

    class DummyResp:
        def __init__(self, ok: bool):
            self.ok = ok

    def fake_post(url, json=None, timeout=20):
        calls.append(json)
        # Fail first HTML call to force plain-text fallback
        if len(calls) == 1:
            return DummyResp(False)
        return DummyResp(True)

    monkeypatch.setattr("engine.pipeline.requests.post", fake_post)
    send_telegram_summary("<b>Title</b> & <bad>\n" + ("x" * 50))
    assert len(calls) == 2
    assert calls[0].get("parse_mode") == "HTML"
    assert "parse_mode" not in calls[1]
    assert "<b>" not in calls[1]["text"]

    # Chunking for >4000 char messages
    calls.clear()
    long_msg = "\n".join([f"Line {i}: " + ("a" * 80) for i in range(60)])
    assert len(long_msg) > 4000
    send_telegram_summary(long_msg)
    assert len(calls) >= 2
    assert all(len(c["text"]) <= 4000 for c in calls)


def test_clean_telegram_bdt_summary_format() -> None:
    from engine.pipeline import _format_bdt_day_time, _format_telegram_batch_report

    now_utc = datetime(2026, 12, 21, 19, 0, tzinfo=timezone.utc)  # 2026-12-22 01:00 AM BDT
    pub_same = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)  # 2026-12-22 03:00 PM BDT (আজ)
    pub_next = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc) # 2026-12-23 02:00 AM BDT (কাল)
    assert _format_bdt_day_time(pub_same, now_utc) == "আজ 3:00 PM"
    assert _format_bdt_day_time(pub_next, now_utc) == "কাল 2:00 AM"

    msg = _format_telegram_batch_report(
        slot_name="short_1",
        format_type="short",
        duration_seconds=48.0,
        master_topic="Buried Vault of Tiwanaku",
        channel_rows=['🌐 JA — আজ 3:00 PM | <a href="https://youtube.com/shorts/abc">YT</a> • <a href="https://facebook.com/reel/123">FB</a>'],
        ok_count=7,
        total_count=7,
    )
    assert "<b>Relic Archive</b>" in msg
    assert "7/7 OK" in msg
    assert "JST" not in msg and "KST" not in msg and "CET" not in msg and "EST" not in msg
    assert "Funnel Long" not in msg
    assert '<a href="https://youtube.com/shorts/abc">YT</a>' in msg
    assert '<a href="https://facebook.com/reel/123">FB</a>' in msg


def test_short_tts_speed_cap_and_atempo_chain() -> None:
    from engine.voice_synthesizer import _build_atempo_chain, _rate_pct_to_str

    # Default TTS speedup/slowdown capped safely at -10%..+10%
    assert _rate_pct_to_str(32) == "+10%"
    assert _rate_pct_to_str(8) == "+8%"
    assert _rate_pct_to_str(-12) == "-10%"
    assert _rate_pct_to_str(-8) == "-8%"

    # Gentle atempo chain for >80s -> 75s
    assert _build_atempo_chain(86.0 / 75.0) == f"atempo={86.0 / 75.0:.4f}"
    # Chained safely when >2.0
    chain = _build_atempo_chain(2.4)
    assert chain.startswith("atempo=2.0,atempo=")


def test_youtube_auto_comment_disabled_and_watermark_filter(tmp_path: Path) -> None:
    from engine.config import ENABLE_YOUTUBE_AUTO_COMMENT

    assert ENABLE_YOUTUBE_AUTO_COMMENT is False
    queue_path = tmp_path / "pending_comments.json"
    pub_time = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)

    # YouTube Long comment is blocked when flag is False
    assert not enqueue_pending_comment(
        platform="youtube",
        language="en",
        video_id="yt_blocked_1",
        publish_at_utc=pub_time.isoformat(),
        topic="Derinkuyu",
        format_type="medium",
        queue_path=queue_path,
    )
    # Facebook Reel & Long comments continue working normally
    assert enqueue_pending_comment(
        platform="facebook",
        language="en",
        video_id="fb_ok_1",
        publish_at_utc=pub_time.isoformat(),
        topic="Derinkuyu",
        format_type="short",
        queue_path=queue_path,
    )
    with patch("engine.comments_queue._post_youtube_comment") as mock_yt, patch(
        "engine.comments_queue._post_facebook_comment"
    ) as mock_fb:
        stats = process_pending_comments(
            queue_path=queue_path,
            now_utc=pub_time + timedelta(minutes=10),
        )
    assert not mock_yt.called
    assert mock_fb.called
    assert stats["posted"] == 1

    # Third-party watermarks / National Geographic borders are rejected
    assert not is_clean_inanimate_hit(
        {"tags": "ancient temple national geographic yellow border", "imageWidth": 1920, "imageHeight": 1080}
    )
    assert not is_clean_inanimate_hit(
        {"tags": "ancient ruins shutterstock watermark", "imageWidth": 1920, "imageHeight": 1080}
    )
    sanitized = sanitize_flux_prompt("Ancient temple natgeo frame watermark")
    assert "no National Geographic yellow border" in sanitized


def test_fetch_facebook_video_insights_safe_handling(monkeypatch) -> None:
    pub = Publisher()
    ch = get_channels("all")[0]
    monkeypatch.setenv(ch["fb_token_env"], "fake_token_never_logged")

    class DummyResp:
        def __init__(self, ok: bool, status_code: int, payload: dict):
            self.ok = ok
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    monkeypatch.setattr(
        "engine.publisher.requests.get",
        lambda *a, **kw: DummyResp(
            True,
            200,
            {"data": [{"name": "total_video_views", "values": [{"value": 125}]}]},
        ),
    )
    ok_res = pub.fetch_facebook_video_insights(ch, "vid_123")
    assert ok_res["status"] == "ok"
    assert ok_res["metrics"]["total_video_views"] == 125
    assert "fake_token_never_logged" not in str(ok_res)

    monkeypatch.setattr(
        "engine.publisher.requests.get",
        lambda *a, **kw: DummyResp(False, 403, {}),
    )
    err_res = pub.fetch_facebook_video_insights(ch, "vid_123")
    assert err_res["status"] == "error"
    assert err_res["http"] == 403
    assert "fake_token_never_logged" not in str(err_res)


def test_off_topic_broll_filter_and_negative_prompt_hardening() -> None:
    from engine.media_fetcher import build_inanimate_stock_queries

    bad_samples = [
        "yellow school bus parked outside",
        "autumn pumpkin halloween harvest",
        "colorful flowers bouquet garden",
        "modern sports car highway",
        "aerial drone flying city",
        "programming code on laptop screen",
    ]
    for tags in bad_samples:
        assert not is_clean_inanimate_hit({"tags": tags, "imageWidth": 1920, "imageHeight": 1080}), tags

    assert is_clean_inanimate_hit(
        {"tags": "ancient bronze relic temple architecture", "imageWidth": 1920, "imageHeight": 1080}
    )

    sanitized = sanitize_flux_prompt("Forgotten bronze chamber in ancient mountain")
    for neg in ("no school bus", "no pumpkin", "no flowers", "no cars", "no drones", "no computer code"):
        assert neg in sanitized

    queries = build_inanimate_stock_queries("school bus pumpkin glowing alloy drone code")
    assert all(w not in queries[0].lower() for w in ("bus", "pumpkin", "drone", "code"))


def test_artifact_cutout_filter_and_dynamic_scene_splitting() -> None:
    from engine.video_composer import _split_scene_durations

    for bad_tag in (
        "ancient relic GBOY synthetic text",
        "bronze plate TRIACT label",
        "pastel background 2d cutout temple",
        "isolated on white clipart vector",
    ):
        assert not is_clean_inanimate_hit({"tags": bad_tag, "imageWidth": 1920, "imageHeight": 1080}), bad_tag

    sanitized = sanitize_flux_prompt("Carved obsidian mirror")
    assert "no gibberish text" in sanitized
    assert "no 2D cutouts" in sanitized
    assert "no pastel background" in sanitized

    # Scenes <= 4.0s stay whole; > 4.0s split into 2.5-3.5s balanced sub-segments
    assert _split_scene_durations(3.2) == [3.2]
    segs = _split_scene_durations(6.4)
    assert len(segs) >= 2
    assert all(2.5 <= s <= 3.5 for s in segs)
    assert round(sum(segs), 3) == 6.4

    segs_long = _split_scene_durations(9.0)
    assert len(segs_long) == 3
    assert all(2.5 <= s <= 3.5 for s in segs_long)


def test_colorbar_glitch_modern_ruin_block_and_subtitle_scene_clamp(tmp_path: Path) -> None:
    from PIL import Image, ImageDraw
    from engine.media_fetcher import is_valid_non_glitch_image
    from engine.video_composer import _split_scene_durations

    # 1. Synthetic SMPTE vertical color-bar frame must be rejected
    cb_path = tmp_path / "colorbars.png"
    cb = Image.new("RGB", (320, 180))
    d = ImageDraw.Draw(cb)
    bar_colors = [(255, 255, 0), (0, 255, 255), (0, 255, 0), (255, 0, 255), (255, 0, 0), (0, 0, 255)]
    bw = 320 // len(bar_colors)
    for i, col in enumerate(bar_colors):
        d.rectangle((i * bw, 0, (i + 1) * bw, 180), fill=col)
    cb.save(cb_path)
    assert not is_valid_non_glitch_image(cb_path)

    # 2. Modern ruins / glitch stock tags must be rejected
    for bad in ("abandoned building modern ruins", "tv screen color bar test pattern", "urban decay graffiti concrete building"):
        assert not is_clean_inanimate_hit({"tags": bad, "imageWidth": 1920, "imageHeight": 1080}), bad

    # 3. Shorts (2.5-3.5s) and Long (3.5-5.5s) holds split cleanly
    s_segs = _split_scene_durations(5.6, max_seg=3.5, target_seg=3.0)
    assert len(s_segs) == 2 and all(2.5 <= x <= 3.5 for x in s_segs)
    l_segs = _split_scene_durations(9.0, max_seg=5.5, target_seg=4.5)
    assert len(l_segs) == 2 and all(3.5 <= x <= 5.5 for x in l_segs)

    # 4. Subtitle end time never bleeds across scene cut (sc0 ends at 2.00s)
    ass_path = tmp_path / "clamped.ass"
    scenes = [
        TimedScene(0, "Ancient iron pillar", "pillar", 0.0, 2.0),
        TimedScene(1, "Defies rust completely", "temple", 2.0, 4.0),
    ]
    bounds = [(1.5, 1.2, "pillar"), (2.1, 0.5, "defies")]
    _write_ass_subtitles(ass_path, bounds, scenes, 1080, 1920, "en")
    ass_txt = ass_path.read_text(encoding="utf-8")
    assert "0:00:01.98" in ass_txt















