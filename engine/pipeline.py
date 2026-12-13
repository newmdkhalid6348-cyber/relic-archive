"""End-to-end multi-threaded video factory pipeline for Relic Archive."""

from __future__ import annotations

import os
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from engine.audio_mixer import mix_voice_with_ambient
from engine.config import (
    FORMAT_SPECS,
    OUTPUT_DIR,
    TEMP_DIR,
    compute_publish_time_utc,
    get_channels,
    resolve_slot_and_mode,
)
from engine.db import DatabaseClient
from engine.media_fetcher import MediaFetcher
from engine.publisher import Publisher
from engine.script_generator import ScriptGenerator
from engine.thumbnail_generator import generate_thumbnail
from engine.video_composer import compose_video
from engine.voice_synthesizer import synthesize_voice_and_subtitles


def send_telegram_summary(message: str) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": message[:4000],
                "parse_mode": "HTML",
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
    db: DatabaseClient,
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

    # 1. Localized script & metadata
    script_data = script_gen.generate_localized_script(master_topic, channel, format_type)

    # 2. Voiceover + WordBoundary .ass subtitles
    voice_mp3, ass_path, timed_scenes, total_dur = synthesize_voice_and_subtitles(
        scenes=script_data["scenes"],
        voice=channel["voice"],
        format_type=format_type,
        language=lang,
        work_dir=work_dir,
    )

    # 3. Ambient audio mix (-14 LUFS, zero music)
    mixed_audio = work_dir / "mixed_audio.m4a"
    mix_voice_with_ambient(voice_mp3, script_data["sfx_mood"], total_dur, mixed_audio)

    # 4. Scene visuals (shared across languages in same run to preserve Flux neurons)
    scene_images: List[Path] = []
    for idx, sc in enumerate(timed_scenes):
        img_path = work_dir / f"scene_{idx:03d}.png"
        if shared_dir is not None and scene_locks is not None and locks_guard is not None:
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
                    )
            shutil.copy2(shared_img, img_path)
        else:
            media_fetcher.fetch_scene_image(
                prompt=sc.visual_prompt,
                out_path=img_path,
                width=spec.width,
                height=spec.height,
                language=lang,
            )
        scene_images.append(img_path)

    # 5. Thumbnail (1920x1080)
    thumb_path: Optional[Path] = None
    if format_type != "short":
        thumb_path = out_dir / "thumbnail.jpg"
        thumb_prompt = timed_scenes[0].visual_prompt if timed_scenes else master_topic
        generate_thumbnail(
            fetcher=media_fetcher,
            visual_prompt=thumb_prompt,
            thumbnail_text=script_data["thumbnail_text"],
            brand_name=channel["brand_name"],
            language=lang,
            out_path=thumb_path,
        )

    # 6. Compose final MP4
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
    )
    # Remove intermediate scenes, clips, and audio chunks immediately after MP4 render
    shutil.rmtree(work_dir, ignore_errors=True)

    publish_at = compute_publish_time_utc(slot_name, batch_index, now_utc=now_utc)
    return {
        "channel": channel,
        "script_data": script_data,
        "video_path": video_path,
        "thumbnail_path": thumb_path,
        "duration_seconds": round(total_dur, 2),
        "publish_at": publish_at,
        "work_dir": work_dir,
    }


def run_pipeline(
    mode: str = "auto",
    region: str = "auto",
    topic: Optional[str] = None,
    platform: str = "all",
    dry_run: bool = False,
) -> Dict[str, Any]:
    now_utc = datetime.now(timezone.utc)
    slot_name, format_type, resolved_region = resolve_slot_and_mode(mode, region, now_utc)
    run_id = f"{now_utc.strftime('%Y%m%d_%H%M')}_{uuid.uuid4().hex[:6]}"

    db = DatabaseClient()
    lock_key = f"relic_{slot_name}_{resolved_region}"
    if not db.acquire_job_lock(lock_key, owner=run_id, ttl_minutes=350):
        return {"status": "locked", "run_id": run_id}

    try:
        channels = get_channels(resolved_region)
        script_gen = ScriptGenerator(db)
        media_fetcher = MediaFetcher(db)
        publisher = Publisher()

        master_topic = script_gen.pick_unique_topic(format_type, forced_topic=topic)
        db.record_used_topic(master_topic, format_type=format_type, region=resolved_region)
        db.log_activity("pipeline", f"Started {run_id}: {master_topic} ({format_type}/{resolved_region})", run_id=run_id)

        # Render all languages in parallel (sharing Flux scene images across languages per run)
        shared_dir = TEMP_DIR / run_id / "_shared_scenes"
        shared_dir.mkdir(parents=True, exist_ok=True)
        scene_locks: Dict[int, threading.Lock] = {}
        locks_guard = threading.Lock()
        max_workers = 2 if format_type == "deep_dive" else 3
        rendered: List[Dict[str, Any]] = []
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
                    db,
                    now_utc,
                    shared_dir,
                    scene_locks,
                    locks_guard,
                ): ch["language"]
                for idx, ch in enumerate(channels)
            }
            for fut in as_completed(futures):
                rendered.append(fut.result())

        # Sort back in stagger order so publishing & summary stay deterministic
        rendered.sort(key=lambda item: item["publish_at"])

        from datetime import timedelta
        first_pub_utc = rendered[0]["publish_at"] if rendered else now_utc
        first_pub_bst = first_pub_utc + timedelta(hours=6)
        en_item = next((r for r in rendered if r["channel"]["language"] == "en"), rendered[0] if rendered else None)
        display_title = en_item["script_data"]["title"] if en_item else master_topic
        display_dur = en_item["duration_seconds"] if en_item else 0

        summary_lines = [
            f"⏰ <b>PRE-SCHEDULED ({resolved_region.upper()}) READY!</b>",
            f"🎯 Launch: {first_pub_bst.strftime('%I:%M %p')} BST ({first_pub_utc.strftime('%I:%M %p')} UTC) [+5m staggered]",
            f"✨ {len(rendered)} Channels Locked &amp; Subtitled!",
            "",
            f"📌 Title: {display_title}",
            f"⏱ Duration: {display_dur:.1f}s",
            f"🏷 Topic: {master_topic}",
            "",
        ]

        for item in rendered:
            ch = item["channel"]
            sd = item["script_data"]
            if dry_run:
                pub_res = {"youtube": {"status": "dry_run"}, "facebook": {"status": "dry_run"}}
            else:
                pub_res = publisher.publish_for_channel(
                    channel=ch,
                    video_path=item["video_path"],
                    thumbnail_path=item["thumbnail_path"],
                    title=sd["title"],
                    description=sd["description"],
                    tags=sd["tags"],
                    publish_at_utc=item["publish_at"],
                    format_type=format_type,
                    platform_override=platform,
                )
                # Immediately delete rendered video & thumbnail right after upload completes
                item["video_path"].unlink(missing_ok=True)
                if item["thumbnail_path"]:
                    item["thumbnail_path"].unlink(missing_ok=True)
                shutil.rmtree(item["video_path"].parent, ignore_errors=True)

            yt_info = pub_res.get("youtube", {})
            fb_info = pub_res.get("facebook", {})
            db.record_video(
                {
                    "run_id": run_id,
                    "topic": master_topic,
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

            pub_bst = (item["publish_at"] + timedelta(hours=6)).strftime("%I:%M %p BST")
            yt_link = yt_info.get("url") or yt_info.get("status", "n/a")
            fb_link = fb_info.get("url") or fb_info.get("status", "n/a")
            summary_lines.append(
                f"🌐 <b>[{ch['language'].upper()}]</b> ({pub_bst}):\n"
                f"  🔴 YouTube: {yt_link}\n"
                f"  🔵 Facebook: {fb_link}\n"
            )

        send_telegram_summary("\n".join(summary_lines))
        return {"status": "ok", "run_id": run_id, "topic": master_topic, "count": len(rendered)}
    finally:
        db.release_job_lock(lock_key)
        # Cleanup temp and output files to keep disk clean
        shutil.rmtree(TEMP_DIR / run_id, ignore_errors=True)
        if not dry_run:
            shutil.rmtree(OUTPUT_DIR / run_id, ignore_errors=True)
