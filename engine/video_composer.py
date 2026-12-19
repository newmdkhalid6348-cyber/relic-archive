"""FFmpeg Video Composer: bright frame-0 opening, Ken Burns cuts, series badge, and .ass burn-in."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List, Optional

from engine.config import FORMAT_SPECS, resolve_font_for_language
from engine.voice_synthesizer import TimedScene, fit_text_to_safe_box


def _ken_burns_expr(motion_id: int, frames: int, width: int, height: int) -> str:
    """Return 4 distinct smooth Ken Burns zoompan filter expressions (no black fade-in)."""
    frames = max(30, frames)
    variant = motion_id % 4
    if variant == 0:
        return (
            f"zoompan=z='min(zoom+0.0008,1.18)':x='iw/2-(iw/zoom/2)':"
            f"y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps=30"
        )
    if variant == 1:
        return (
            f"zoompan=z='if(lte(zoom,1.0),1.18,max(1.0,zoom-0.0008))':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps=30"
        )
    if variant == 2:
        return (
            f"zoompan=z='1.12':x='(iw-iw/zoom)*on/{frames}':"
            f"y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps=30"
        )
    return (
        f"zoompan=z='1.12':x='(iw-iw/zoom)*(1-on/{frames})':"
        f"y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps=30"
    )


def compose_video(
    scene_images: List[Path],
    timed_scenes: List[TimedScene],
    mixed_audio: Path,
    ass_path: Path,
    format_type: str,
    language_index: int,
    watermark_text: str,
    out_video: Path,
    work_dir: Path,
    language: str = "en",
    series_badge: Optional[str] = None,
    hook_text: Optional[str] = None,
) -> Path:
    """
    Render each scene with Ken Burns motion (frame 0.0s bright, zero fade-from-black),
    overlay safe-zone watermark & optional opening series badge, and burn .ass subtitles.
    """
    spec = FORMAT_SPECS[format_type]
    clip_paths: List[Path] = []

    for idx, (img_path, sc) in enumerate(zip(scene_images, timed_scenes)):
        dur = max(1.0, sc.end_sec - sc.start_sec)
        frames = int(round(dur * spec.fps))
        zp = _ken_burns_expr(idx + language_index, frames, spec.width, spec.height)
        clip_path = work_dir / f"clip_{idx:03d}.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loop",
                "1",
                "-i",
                str(img_path),
                "-vf",
                f"scale={spec.width * 2}:{spec.height * 2},{zp},format=yuv420p",
                "-t",
                f"{dur:.3f}",
                "-c:v",
                "libx264",
                "-preset",
                spec.ffmpeg_preset,
                "-threads",
                "0",
                "-an",
                str(clip_path),
            ],
            capture_output=True,
            check=True,
            timeout=600,
        )
        clip_paths.append(clip_path)

    concat_txt = work_dir / "clips.concat.txt"
    concat_txt.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in clip_paths),
        encoding="utf-8",
    )

    ass_escaped = ass_path.resolve().as_posix().replace(":", r"\:")
    safe_wm = watermark_text.replace("'", "").replace(":", "")
    is_portrait = spec.height > spec.width
    wm_pos = "x=48:y=165" if is_portrait else "x=w-tw-48:y=36"
    wm_size = 22 if is_portrait else 26
    resolved_font = resolve_font_for_language(language, weight="bold")
    font_arg = ""
    if resolved_font and Path(resolved_font).exists():
        font_esc = Path(resolved_font).resolve().as_posix().replace(":", r"\:")
        font_arg = f":fontfile='{font_esc}'"

    wm_filter = (
        f"drawtext=text='{safe_wm}'{font_arg}:fontcolor=0xD4AF37@0.58:"
        f"fontsize={wm_size}:{wm_pos}"
    )

    vf_parts = [f"ass='{ass_escaped}'", wm_filter]

    # Opening on-screen 5-part series badge (0.0s to 3.5s) strictly inside safe-zone
    if series_badge and is_portrait:
        badge_txt, badge_fs = fit_text_to_safe_box(
            series_badge.upper() if language not in {"ja", "ko"} else series_badge,
            language,
            base_font_size=32,
            max_box_px=int(spec.width * 0.65),
            max_lines=1,
        )
        safe_badge = badge_txt.replace("'", "").replace(":", "").replace("\\N", " ")
        vf_parts.append(
            f"drawtext=text='{safe_badge}'{font_arg}:fontcolor=0x0B0C10:fontsize={badge_fs}:"
            f"box=1:boxcolor=0xD4AF37@0.94:boxborderw=14:x=48:y=215:enable='between(t,0,3.5)'"
        )

    # First-1.5s bold scroll-stopping on-screen hook (0.0s to 1.8s) strictly inside 80% safe-zone
    if hook_text and hook_text.strip():
        hook_wrapped, hook_fs = fit_text_to_safe_box(
            hook_text.strip().upper() if language not in {"ja", "ko"} else hook_text.strip(),
            language,
            base_font_size=64 if is_portrait else 70,
            max_box_px=int(spec.width * 0.78),
            max_lines=2,
        )
        hook_lines = [ln.replace("'", "").replace(":", "").strip() for ln in hook_wrapped.split("\\N") if ln.strip()]
        base_y = 320 if is_portrait else 96
        for h_idx, h_line in enumerate(hook_lines[:2]):
            line_y = base_y + h_idx * int(hook_fs * 1.28)
            vf_parts.append(
                f"drawtext=text='{h_line}'{font_arg}:fontcolor=0xF5F2EB:fontsize={hook_fs}:"
                f"box=1:boxcolor=0x0B0C10@0.78:boxborderw=16:x=(w-text_w)/2:y={line_y}:enable='between(t,0,1.8)'"
            )

    # Dynamic scene-by-scene data/fact callout badges (e.g. '12,000 YEARS', '100 TONS') after 2.0s
    badge_y = 290 if is_portrait else 56
    last_badge_end = 2.0
    for sc in timed_scenes:
        if sc.start_sec < last_badge_end or sc.end_sec - sc.start_sec < 1.4:
            continue
        raw_fact = (sc.fact_badge or "").strip()
        if not raw_fact:
            # Auto-extract striking numeric callout if scene narration contains one
            import re as _re
            m_num = _re.search(r"\b(\d[\d,\.]*\s*(?:%|tons?|years?|km|m|ft|kg|bc|bce)?)\b", sc.narration, flags=_re.IGNORECASE)
            if m_num and len(m_num.group(1).strip()) >= 2:
                raw_fact = m_num.group(1).strip().upper()
        if not raw_fact:
            continue
        fact_txt, fact_fs = fit_text_to_safe_box(
            raw_fact.upper() if language not in {"ja", "ko"} else raw_fact,
            language,
            base_font_size=34 if is_portrait else 32,
            max_box_px=int(spec.width * 0.68),
            max_lines=1,
        )
        safe_fact = fact_txt.replace("'", "").replace(":", "").replace("\\N", " ").strip()
        if not safe_fact:
            continue
        b_start = round(sc.start_sec + 0.15, 2)
        b_end = round(min(sc.end_sec - 0.1, b_start + 2.6), 2)
        if b_end > b_start + 0.8:
            vf_parts.append(
                f"drawtext=text='{safe_fact}'{font_arg}:fontcolor=0xD4AF37:fontsize={fact_fs}:"
                f"box=1:boxcolor=0x0B0C10@0.86:boxborderw=14:x=(w-text_w)/2:y={badge_y}:"
                f"enable='between(t,{b_start},{b_end})'"
            )
            last_badge_end = b_end + 1.2

    out_video.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_txt),
            "-i",
            str(mixed_audio),
            "-vf",
            ",".join(vf_parts),
            "-c:v",
            "libx264",
            "-preset",
            spec.ffmpeg_preset,
            "-crf",
            "21",
            "-threads",
            "0",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_video),
        ],
        capture_output=True,
        check=True,
        timeout=1800,
    )
    return out_video
