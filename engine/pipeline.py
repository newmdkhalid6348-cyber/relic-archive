"""End-to-end video factory pipeline with 6h pre-rendering, 5-part series, and Long-Video funnel."""

from __future__ import annotations

import html
import os
import re
import shutil
import threading
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import requests

from engine.audio_mixer import mix_voice_with_ambient
from engine.comments_queue import clean_localized_topic, enqueue_pending_comment
from engine.config import (
    BDT_TZ,
    ENABLE_YOUTUBE_AUTO_COMMENT,
    FORMAT_SPECS,
    OUTPUT_DIR,
    TEMP_DIR,
    compute_publish_time_utc,
    get_channels,
    resolve_slot_and_mode,
)
from engine.db import DatabaseClient
from engine.history import HistoryManager
from engine.media_fetcher import MediaFetcher
from engine.publisher import Publisher, sanitize_facebook_reel_caption
from engine.script_generator import ScriptGenerator
from engine.thumbnail_generator import generate_thumbnail
from engine.video_composer import compose_video
from engine.voice_synthesizer import synthesize_voice_and_subtitles


def _format_bdt_day_time(publish_at_utc: datetime, now_utc: datetime) -> str:
    """Format UTC publish timestamp strictly in Asia/Dhaka time using 'আজ'/'কাল'."""
    now_bdt = now_utc.astimezone(BDT_TZ)
    pub_bdt = publish_at_utc.astimezone(BDT_TZ)
    day_diff = (pub_bdt.date() - now_bdt.date()).days
    if day_diff == 0:
        day_lbl = "আজ"
    elif day_diff == 1:
        day_lbl = "কাল"
    else:
        day_lbl = pub_bdt.strftime("%d %b")
    hour_12 = pub_bdt.hour % 12 or 12
    ampm = "AM" if pub_bdt.hour < 12 else "PM"
    return f"{day_lbl} {hour_12}:{pub_bdt.minute:02d} {ampm}"


def _format_telegram_batch_report(
    slot_name: str,
    format_type: str,
    duration_seconds: float,
    master_topic: str,
    channel_rows: List[str],
    ok_count: int,
    total_count: int,
    failed_langs: Optional[List[str]] = None,
) -> str:
    """Build compact HTML Telegram summary with ONLY Asia/Dhaka time and clickable YT • FB links."""
    slot_labels = {
        "short_1": "Short #1",
        "short_2": "Short #2",
        "short_3": "Short #3",
        "long": "Long (8-12m)" if format_type == "medium" else "Long (30-40m)",
    }
    batch_lbl = slot_labels.get(slot_name, slot_name)
    dur_str = (
        f"{int(duration_seconds // 60)}m {int(duration_seconds % 60)}s"
        if duration_seconds >= 60
        else f"{duration_seconds:.0f}s"
    )
    lines = [
        f"<b>Relic Archive</b> • {batch_lbl} • {dur_str} • {ok_count}/{total_count} OK",
        f"Topic: {html.escape(master_topic)}",
        "",
    ]
    lines.extend(channel_rows)
    if failed_langs:
        lines.append("")
        lines.append("⚠️ " + ", ".join(html.escape(e) for e in failed_langs))
    return "\n".join(lines).strip()


def send_telegram_summary(message: str) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks: List[str] = []
    text = message or ""
    if len(text) <= 4000:
        chunks = [text]
    else:
        buf = ""
        for line in text.splitlines(keepends=True):
            if len(buf) + len(line) > 3950 and buf:
                chunks.append(buf.rstrip())
                buf = ""
            buf += line[:3950]
        if buf:
            chunks.append(buf.rstrip())

    for chunk in chunks:
        try:
            resp = requests.post(
                api_url,
                json={
                    "chat_id": chat_id,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
            if not getattr(resp, "ok", True):
                plain = re.sub(r"<[^>]+>", "", chunk)
                requests.post(
                    api_url,
                    json={
                        "chat_id": chat_id,
                        "text": plain[:4000],
                        "disable_web_page_preview": True,
                    },
                    timeout=20,
                )
        except Exception:
            pass


def _process_single_language(
    run_id: str,
    master_topic: str,
    channel: Dict[str, Any],
    batch_index: int,
    slot_name: str,
    format_type: str,
    script_gen: ScriptGenerator,
    media_fetcher: MediaFetcher,
    history: HistoryManager,
    now_utc: datetime,
    shared_dir: Optional[Path] = None,
    scene_locks: Optional[Dict[int, threading.Lock]] = None,
    locks_guard: Optional[threading.Lock] = None,
) -> Dict[str, Any]:
    lang = channel["language"]
    spec = FORMAT_SPECS[format_type]
    work_dir = TEMP_DIR / run_id / lang
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir = OUTPUT_DIR / run_id / lang
    out_dir.mkdir(parents=True, exist_ok=True)

    publish_at = compute_publish_time_utc(
        slot_name, batch_index, now_utc=now_utc, channel=channel
    )
    if format_type == "short":
        publish_at = history.enforce_short_rolling_cap_and_gap(
            lang, publish_at, min_gap_hours=4.0, max_per_24h=3
        )
    publish_date_bdt = publish_at.astimezone(BDT_TZ).strftime("%Y-%m-%d")

    series_id: Optional[str] = None
    episode_num = 1
    series_theme: Optional[str] = None
    linked_long: Optional[Dict[str, Any]] = None
    lang_topic = master_topic

    if format_type == "short":
        series_id, episode_num, series_theme = history.get_next_series_episode(
            lang, topic_hint=master_topic
        )
        if slot_name == "short_3":
            linked_long = history.get_long_video_for_date(lang, publish_date_bdt)
            if linked_long and linked_long.get("topic"):
                lang_topic = linked_long["topic"]

    # 1. Localized script & metadata
    script_data = script_gen.generate_localized_script(
        master_topic=lang_topic,
        channel=channel,
        format_type=format_type,
        slot_type=slot_name,
        episode_num=episode_num,
        linked_long_video=linked_long,
    )

    # Inject top-of-description Long Video CTA for YouTube Short #3 funnel.
    # Facebook Reels captions NEVER contain URLs (strictly 2-line curiosity hook).
    yt_desc = script_data["description"]
    if format_type == "short":
        fb_desc = sanitize_facebook_reel_caption(
            script_data["title"], script_data["description"], language=lang
        )
    else:
        fb_desc = script_data["description"]

    if slot_name == "short_3" and linked_long:
        prefix = channel.get("long_cta_prefix", "Watch the full investigation here:")
        if linked_long.get("youtube_video_id"):
            yt_long_url = f"https://www.youtube.com/watch?v={linked_long['youtube_video_id']}"
            yt_desc = f"🎬 {prefix} {yt_long_url}\n\n{yt_desc}"

    # 2. Voiceover + WordBoundary safe-zone .ass subtitles
    voice_mp3, ass_path, timed_scenes, total_dur = synthesize_voice_and_subtitles(
        scenes=script_data["scenes"],
        voice=channel["voice"],
        format_type=format_type,
        language=lang,
        work_dir=work_dir,
    )

    # 3. Ambient audio mix (-14 LUFS, zero music) + subtle scene-cut whoosh punches
    mixed_audio = work_dir / "mixed_audio.m4a"
    cut_times = [sc.start_sec for sc in timed_scenes[1:]] if format_type == "short" else [
        sc.start_sec for sc in timed_scenes[1:9]
    ]
    mix_voice_with_ambient(
        voice_mp3, script_data["sfx_mood"], total_dur, mixed_audio, cut_times=cut_times
    )

    # 4. Scene visuals (shared across languages in same run to preserve Flux neurons)
    scene_images: List[Path] = []
    for idx, sc in enumerate(timed_scenes):
        img_path = work_dir / f"scene_{idx:03d}.png"
        if (
            shared_dir is not None
            and scene_locks is not None
            and locks_guard is not None
            and slot_name != "short_3"
        ):
            with locks_guard:
                lock = scene_locks.setdefault(idx, threading.Lock())
            with lock:
                shared_img = shared_dir / f"scene_{idx:03d}.png"
                if not shared_img.exists():
                    media_fetcher.fetch_scene_image(
                        prompt=sc.visual_prompt,
                        out_path=shared_img,
                        width=spec.width,
                        height=spec.height,
                        language=lang,
                        is_hook=(idx == 0),
                    )
            shutil.copy2(shared_img, img_path)
        else:
            media_fetcher.fetch_scene_image(
                prompt=sc.visual_prompt,
                out_path=img_path,
                width=spec.width,
                height=spec.height,
                language=lang,
                is_hook=(idx == 0),
            )
        scene_images.append(img_path)

    # 5. High-CTR Thumbnail (1920x1080) for medium & deep_dive
    thumb_path: Optional[Path] = None
    if format_type != "short":
        thumb_path = out_dir / "thumbnail.jpg"
        thumb_prompt = (
            script_data.get("thumbnail_prompt")
            or (timed_scenes[0].visual_prompt if timed_scenes else lang_topic)
        )
        generate_thumbnail(
            fetcher=media_fetcher,
            visual_prompt=thumb_prompt,
            thumbnail_text=script_data["thumbnail_text"],
            brand_name=channel["brand_name"],
            language=lang,
            out_path=thumb_path,
            variation_seed=zlib.crc32(f"{lang}:{script_data['title']}".encode("utf-8")) + batch_index,
        )

    # 6. Compose final MP4 (frame 0.0s bright, opening series badge on Shorts)
    video_path = out_dir / f"{lang}_{format_type}.mp4"
    compose_video(
        scene_images=scene_images,
        timed_scenes=timed_scenes,
        mixed_audio=mixed_audio,
        ass_path=ass_path,
        format_type=format_type,
        language_index=batch_index,
        watermark_text=channel["watermark"],
        out_video=video_path,
        work_dir=work_dir,
        language=lang,
        series_badge=script_data.get("series_badge") if format_type == "short" else None,
        hook_text=script_data.get("thumbnail_text"),
    )
    shutil.rmtree(work_dir, ignore_errors=True)

    return {
        "channel": channel,
        "topic": lang_topic,
        "script_data": script_data,
        "yt_description": yt_desc,
        "fb_description": fb_desc,
        "video_path": video_path,
        "thumbnail_path": thumb_path,
        "duration_seconds": round(total_dur, 2),
        "publish_at": publish_at,
        "publish_date_bdt": publish_date_bdt,
        "series_id": series_id,
        "episode_num": episode_num if format_type == "short" else None,
        "series_theme": series_theme,
        "linked_long": linked_long,
    }


def run_pipeline(
    mode: str = "auto",
    region: str = "auto",
    topic: Optional[str] = None,
    platform: str = "all",
    dry_run: bool = False,
    slot: str = "auto",
    language: str = "all",
) -> Dict[str, Any]:
    now_utc = datetime.now(timezone.utc)
    channels = get_channels(region=region if region != "auto" else "all", language=language)
    first_ch = channels[0] if channels else None
    slot_name, format_type, resolved_region = resolve_slot_and_mode(
        mode_arg=mode,
        region_arg=region,
        now_utc=now_utc,
        slot_arg=slot,
        channel=first_ch,
    )
    run_id = f"{now_utc.strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:6]}"

    db = DatabaseClient()
    history = HistoryManager()
    lock_ttl = 90 if format_type == "short" else 350
    lock_key = f"relic_{slot_name}_{language}_{resolved_region}"
    if not db.acquire_job_lock(lock_key, owner=run_id, ttl_minutes=lock_ttl):
        return {"status": "locked", "run_id": run_id}

    try:
        script_gen = ScriptGenerator(db, history=history)
        media_fetcher = MediaFetcher(db)
        publisher = Publisher()

        master_topic = script_gen.pick_unique_topic(format_type, forced_topic=topic)
        db.record_used_topic(master_topic, format_type=format_type, region=resolved_region)
        db.log_activity(
            "pipeline",
            f"Started {run_id}: {master_topic} ({slot_name}/{format_type}/{language})",
            run_id=run_id,
        )

        shared_dir = TEMP_DIR / run_id / "_shared_scenes"
        shared_dir.mkdir(parents=True, exist_ok=True)
        scene_locks: Dict[int, threading.Lock] = {}
        locks_guard = threading.Lock()
        max_workers = 1 if (len(channels) == 1 or format_type == "deep_dive") else 3

        rendered: List[Dict[str, Any]] = []
        failed_langs: List[str] = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(
                    _process_single_language,
                    run_id,
                    master_topic,
                    ch,
                    idx,
                    slot_name,
                    format_type,
                    script_gen,
                    media_fetcher,
                    history,
                    now_utc,
                    shared_dir,
                    scene_locks,
                    locks_guard,
                ): ch["language"]
                for idx, ch in enumerate(channels)
            }
            for fut in as_completed(futures):
                lang_code = futures[fut]
                try:
                    rendered.append(fut.result())
                except Exception as lang_exc:
                    failed_langs.append(f"{lang_code.upper()}: {str(lang_exc)[:120]}")
                    db.log_activity(
                        "pipeline_error",
                        f"Language {lang_code} failed in {run_id}: {str(lang_exc)[:240]}",
                        run_id=run_id,
                    )

        if not rendered and failed_langs:
            raise RuntimeError(f"All languages failed in {run_id}: {'; '.join(failed_langs)}")

        rendered.sort(key=lambda item: item["publish_at"])

        en_item = next(
            (r for r in rendered if r["channel"]["language"] == "en"),
            rendered[0] if rendered else None,
        )
        display_dur = float(en_item["duration_seconds"] if en_item else 0)
        channel_rows: List[str] = []
        ok_count = 0

        for item in rendered:
            ch = item["channel"]
            sd = item["script_data"]
            if dry_run:
                pub_res = {"youtube": {"status": "dry_run"}, "facebook": {"status": "dry_run"}}
            else:
                vp = item["video_path"]
                if not vp.exists() or vp.stat().st_size <= 1024:
                    pub_res = {
                        "youtube": {"status": "error", "error": "Invalid or empty MP4 output"},
                        "facebook": {"status": "error", "error": "Invalid or empty MP4 output"},
                    }
                    failed_langs.append(f"{ch['language'].upper()}: Invalid/empty MP4")
                else:
                    pub_res = publisher.publish_for_channel(
                        channel=ch,
                        video_path=vp,
                        thumbnail_path=item["thumbnail_path"],
                        title=sd["title"],
                        description=item["yt_description"],
                        tags=sd["tags"],
                        publish_at_utc=item["publish_at"],
                        format_type=format_type,
                        platform_override=platform,
                        fb_description=item["fb_description"],
                        hashtags=sd.get("hashtags"),
                    )
                vp.unlink(missing_ok=True)
                if item["thumbnail_path"]:
                    item["thumbnail_path"].unlink(missing_ok=True)
                shutil.rmtree(vp.parent, ignore_errors=True)

            yt_info = pub_res.get("youtube", {})
            fb_info = pub_res.get("facebook", {})
            if yt_info.get("status") in {"error", "quota_exceeded"}:
                yt_err = str(yt_info.get("error") or yt_info.get("status"))[:100]
                failed_langs.append(f"{ch['language'].upper()} YT: {yt_err}")
                db.log_activity("upload_error", f"YT {ch['language']} failed: {yt_err}", run_id=run_id)
            if fb_info.get("status") == "error":
                fb_err = str(fb_info.get("error") or "error")[:100]
                failed_langs.append(f"{ch['language'].upper()} FB: {fb_err}")
                db.log_activity("upload_error", f"FB {ch['language']} failed: {fb_err}", run_id=run_id)
            if (
                yt_info.get("status") in {"scheduled", "dry_run"}
                or fb_info.get("status") in {"scheduled", "dry_run"}
            ):
                ok_count += 1

            if not dry_run:
                comment_topic = (
                    item["topic"]
                    if ch["language"] == "en"
                    else (clean_localized_topic(sd["title"]) or item["topic"])
                )
                try:
                    if (
                        ENABLE_YOUTUBE_AUTO_COMMENT
                        and yt_info.get("status") == "scheduled"
                        and yt_info.get("video_id")
                    ):
                        enqueue_pending_comment(
                            platform="youtube",
                            language=ch["language"],
                            video_id=yt_info.get("video_id"),
                            publish_at_utc=yt_info.get("publish_at"),
                            topic=comment_topic,
                            format_type=format_type,
                            playlist_url=yt_info.get("playlist_url"),
                            custom_comment=sd.get("first_comment"),
                        )
                except Exception:
                    pass
                try:
                    if fb_info.get("status") == "scheduled" and fb_info.get("video_id"):
                        enqueue_pending_comment(
                            platform="facebook",
                            language=ch["language"],
                            video_id=fb_info.get("video_id"),
                            publish_at_utc=fb_info.get("publish_at"),
                            topic=comment_topic,
                            format_type=format_type,
                            custom_comment=sd.get("first_comment"),
                        )
                except Exception:
                    pass

            history.record_entry(
                language=ch["language"],
                slot_type=slot_name,
                format_type=format_type,
                topic=item["topic"],
                title=sd["title"],
                description=item["yt_description"],
                hashtags=sd["hashtags"],
                scenes=sd["scenes"],
                publish_date_bdt=item["publish_date_bdt"],
                publish_at_utc=item["publish_at"].isoformat(),
                youtube_video_id=yt_info.get("video_id"),
                facebook_video_id=fb_info.get("video_id"),
                series_id=item["series_id"],
                episode_num=item["episode_num"],
                series_theme=item["series_theme"],
            )

            db.record_video(
                {
                    "run_id": run_id,
                    "topic": item["topic"],
                    "language": ch["language"],
                    "format_type": format_type,
                    "title": sd["title"],
                    "duration_seconds": item["duration_seconds"],
                    "youtube_video_id": yt_info.get("video_id"),
                    "youtube_status": yt_info.get("status"),
                    "youtube_publish_at": item["publish_at"].isoformat(),
                    "facebook_video_id": fb_info.get("video_id"),
                    "facebook_status": fb_info.get("status"),
                    "facebook_publish_at": fb_info.get("publish_at"),
                }
            )

            bdt_label = _format_bdt_day_time(item["publish_at"], now_utc)
            yt_url = yt_info.get("url") or ""
            fb_url = fb_info.get("url") or ""
            yt_cell = f'<a href="{html.escape(yt_url, quote=True)}">YT</a>' if yt_url.startswith("http") else f"YT ({yt_info.get('status', 'n/a')})"
            fb_cell = f'<a href="{html.escape(fb_url, quote=True)}">FB</a>' if fb_url.startswith("http") else f"FB ({fb_info.get('status', 'n/a')})"
            channel_rows.append(
                f"🌐 {ch['language'].upper()} — {bdt_label} | {yt_cell} • {fb_cell}"
            )

        summary_text = _format_telegram_batch_report(
            slot_name=slot_name,
            format_type=format_type,
            duration_seconds=display_dur,
            master_topic=master_topic,
            channel_rows=channel_rows,
            ok_count=ok_count,
            total_count=len(channels),
            failed_langs=failed_langs,
        )
        send_telegram_summary(summary_text)
        return {
            "status": "ok",
            "run_id": run_id,
            "slot": slot_name,
            "format": format_type,
            "topic": master_topic,
            "count": len(rendered),
        }
    finally:
        db.release_job_lock(lock_key)
        shutil.rmtree(TEMP_DIR / run_id, ignore_errors=True)
        if not dry_run:
            shutil.rmtree(OUTPUT_DIR / run_id, ignore_errors=True)
