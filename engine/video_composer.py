"""FFmpeg Video Composer: bright frame-0 opening, Ken Burns cuts, series badge, and .ass burn-in."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw

from engine.config import FORMAT_SPECS, THEME_GOLD_RGB, resolve_font_for_language
from engine.voice_synthesizer import TimedScene, fit_text_to_safe_box


def _ken_burns_expr(
    motion_id: int, frames: int, width: int, height: int, fps: int = 30
) -> str:
    """Return 4 distinct smooth Ken Burns zoompan filter expressions scaled cleanly for target FPS."""
    frames = max(30, frames)
    zoom_step = round(0.0008 * (30.0 / max(1, fps)), 6)
    variant = motion_id % 4
    if variant == 0:
        return (
            f"zoompan=z='min(zoom+{zoom_step},1.18)':x='iw/2-(iw/zoom/2)':"
            f"y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps}"
        )
    if variant == 1:
        return (
            f"zoompan=z='if(lte(zoom,1.0),1.18,max(1.0,zoom-{zoom_step}))':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps}"
        )
    if variant == 2:
        return (
            f"zoompan=z='1.12':x='(iw-iw/zoom)*on/{frames}':"
            f"y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps}"
        )
    return (
        f"zoompan=z='1.12':x='(iw-iw/zoom)*(1-on/{frames})':"
        f"y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps}"
    )


def _split_scene_durations(
    dur: float, max_seg: float = 4.0, target_seg: float = 3.0
) -> List[float]:
    """Split any scene longer than max_seg into balanced sub-segments (~2.5-3.5s for Shorts)."""
    total = max(1.0, float(dur))
    if total <= max_seg:
        return [total]
    parts = max(2, int(round(total / target_seg)))
    while (total / parts) > max_seg:
        parts += 1
    seg = total / parts
    return [seg] * parts


def _safe_drawtext(text: str) -> str:
    """Sanitize text for FFmpeg drawtext so special chars (%, :, ', ,, ;, \\, [, ]) never break filtergraph."""
    s = (text or "").replace("\\N", " ")
    for ch in ("'", '"', ":", ";", "\\", "[", "]", ",", "{", "}"):
        s = s.replace(ch, "")
    s = s.replace("%", " pct")
    return " ".join(s.split()).strip()


def _generate_motion_hud_assets(
    work_dir: Path, width: int, height: int, is_portrait: bool
) -> Tuple[Path, Path, int]:
    """Generate programmatic Antique Gold corner HUD frame & animated progress bar strip."""
    bar_y = 116 if is_portrait else 0
    frame_path = work_dir / "hud_frame.png"
    bar_path = work_dir / "hud_bar.png"

    hud = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(hud)
    gold_soft = (*THEME_GOLD_RGB, 125)
    track_col = (255, 255, 255, 45)

    # Progress bar track + 25%/50%/75% tick markers
    draw.rectangle((0, bar_y, width, bar_y + 5), fill=track_col)
    for frac in (0.25, 0.5, 0.75):
        tx = int(width * frac)
        draw.line([(tx, bar_y - 2), (tx, bar_y + 7)], fill=gold_soft, width=2)

    # Minimal Antique Gold corner archive brackets inside safe zone
    pad_x = 36
    top_y = 136 if is_portrait else 24
    bot_y = height - 470 if is_portrait else height - 24
    arm = 32
    draw.line([(pad_x, top_y + arm), (pad_x, top_y), (pad_x + arm, top_y)], fill=gold_soft, width=3)
    draw.line(
        [(width - pad_x - arm, top_y), (width - pad_x, top_y), (width - pad_x, top_y + arm)],
        fill=gold_soft,
        width=3,
    )
    draw.line([(pad_x, bot_y - arm), (pad_x, bot_y), (pad_x + arm, bot_y)], fill=gold_soft, width=3)
    draw.line(
        [(width - pad_x - arm, bot_y), (width - pad_x, bot_y), (width - pad_x, bot_y - arm)],
        fill=gold_soft,
        width=3,
    )
    hud.save(frame_path, format="PNG")

    bar = Image.new("RGBA", (width, 5), (*THEME_GOLD_RGB, 240))
    bar.save(bar_path, format="PNG")
    return frame_path, bar_path, bar_y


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

    is_short_fmt = format_type == "short"
    max_seg = 4.0 if is_short_fmt else 12.0
    target_seg = 3.0 if is_short_fmt else 8.0
    sub_counter = 0

    for idx, (img_path, sc) in enumerate(zip(scene_images, timed_scenes)):
        dur = max(1.0, sc.end_sec - sc.start_sec)
        seg_durs = _split_scene_durations(dur, max_seg=max_seg, target_seg=target_seg)
        for s_idx, seg_dur in enumerate(seg_durs):
            frames = max(spec.fps, int(round(seg_dur * spec.fps)))
            zp = _ken_burns_expr(sub_counter + language_index, frames, spec.width, spec.height, fps=spec.fps)
            sub_counter += 1
            clip_path = work_dir / f"clip_{idx:03d}_{s_idx:02d}.mp4"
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
                    f"{seg_dur:.3f}",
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
                timeout=900,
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
        f"drawtext=text='{safe_wm}'{font_arg}:fontcolor=0xD4AF37@0.92:"
        f"fontsize={wm_size}:box=1:boxcolor=0x0B0C10@0.72:boxborderw=10:{wm_pos}"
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
        safe_badge = _safe_drawtext(badge_txt)
        vf_parts.append(
            f"drawtext=text='{safe_badge}'{font_arg}:fontcolor=0x0B0C10:fontsize={badge_fs}:"
            f"box=1:boxcolor=0xD4AF37@0.94:boxborderw=14:x=48:y=215:enable='between(t,0,3.5)'"
        )

    # First-2.0s bold scroll-stopping Shorts Cover / Pattern Interrupt hook inside 78% safe-zone
    if hook_text and hook_text.strip():
        hook_wrapped, hook_fs = fit_text_to_safe_box(
            hook_text.strip().upper() if language not in {"ja", "ko"} else hook_text.strip(),
            language,
            base_font_size=68 if is_portrait else 72,
            max_box_px=int(spec.width * 0.78),
            max_lines=2,
        )
        hook_lines = [_safe_drawtext(ln) for ln in hook_wrapped.split("\\N") if _safe_drawtext(ln)]
        base_y = 320 if is_portrait else 96
        hook_palette = ("0xFFD466", "0xFF8C42", "0x63F2E8", "0xD4AF37")
        top_color = hook_palette[language_index % len(hook_palette)]
        for h_idx, h_line in enumerate(hook_lines[:2]):
            line_y = base_y + h_idx * int(hook_fs * 1.28)
            line_color = top_color if h_idx == 0 else "0xFFFFFF"
            vf_parts.append(
                f"drawtext=text='{h_line}'{font_arg}:fontcolor={line_color}:fontsize={hook_fs}:"
                f"bordercolor=0x000000:borderw=4:shadowcolor=0x000000@0.95:shadowx=3:shadowy=4:"
                f"box=1:boxcolor=0x0B0C10@0.84:boxborderw=18:x=(w-text_w)/2:y={line_y}:enable='between(t,0,2.0)'"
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
        safe_fact = _safe_drawtext(fact_txt)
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

    total_dur = max(1.0, timed_scenes[-1].end_sec if timed_scenes else 30.0)
    hud_frame_path, hud_bar_path, bar_y = _generate_motion_hud_assets(
        work_dir, spec.width, spec.height, is_portrait
    )

    # Live ticking archive completion percentage HUD (0% -> 100%)
    pct_x = "w-148" if is_portrait else "48"
    pct_y = "162" if is_portrait else "34"
    vf_parts.append(
        f"drawtext=text='%{{eif\\:min(100,floor(100*t/{total_dur:.2f}))\\:d}}%'{font_arg}:"
        f"fontcolor=0xD4AF37@0.85:fontsize=24:x={pct_x}:y={pct_y}"
    )

    base_chain = ",".join(vf_parts)
    filter_complex = (
        f"[0:v]{base_chain}[vbase];"
        f"[vbase][2:v]overlay=0:0:shortest=1[vhud];"
        f"[vhud][3:v]overlay=x='-w+(w*min(1,t/{total_dur:.2f}))':y={bar_y}:shortest=1[outv]"
    )

    out_video.parent.mkdir(parents=True, exist_ok=True)
    concat_timeout = 3600 if format_type == "deep_dive" else 1800
    cmd = [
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
        "-loop",
        "1",
        "-i",
        str(hud_frame_path),
        "-loop",
        "1",
        "-i",
        str(hud_bar_path),
        "-filter_complex",
        filter_complex,
        "-map",
        "[outv]",
        "-map",
        "1:a",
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
    ]
    last_err = ""
    for attempt in range(2):
        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=concat_timeout)
            return out_video
        except subprocess.TimeoutExpired:
            last_err = f"FFmpeg concat timed out after {concat_timeout}s ({format_type})"
        except subprocess.CalledProcessError as exc:
            tail = (exc.stderr or "").strip().splitlines()
            reason = tail[-1][:180] if tail else f"exit code {exc.returncode}"
            last_err = f"FFmpeg concat failed (code {exc.returncode}): {reason}"
        if attempt == 0:
            out_video.unlink(missing_ok=True)
    raise RuntimeError(last_err)
