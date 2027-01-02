"""Voiceover synthesis with edge-tts, 2400-char chunking, auto-calibration, and 80%-safe-zone .ass subtitles."""

from __future__ import annotations

import asyncio
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

import edge_tts
from PIL import ImageFont

from engine.config import FORMAT_SPECS, resolve_font_for_language


@dataclass
class TimedScene:
    index: int
    narration: str
    visual_prompt: str
    start_sec: float
    end_sec: float
    fact_badge: str = ""


def _split_text_sentence_safe(text: str, max_chars: int = 2400) -> List[str]:
    """Split long narration into sentence-safe chunks <= max_chars to avoid edge-tts timeouts."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_chars:
        return [text] if text else []

    sentences = re.split(r"(?<=[.!?。！？])\s+", text)
    chunks: List[str] = []
    current = ""
    for sent in sentences:
        if len(sent) > max_chars:
            for i in range(0, len(sent), max_chars):
                part = sent[i : i + max_chars].strip()
                if part:
                    if current:
                        chunks.append(current)
                        current = ""
                    chunks.append(part)
            continue

        if len(current) + len(sent) + 1 <= max_chars:
            current = f"{current} {sent}".strip() if current else sent
        else:
            if current:
                chunks.append(current)
            current = sent
    if current:
        chunks.append(current)
    return chunks


def _format_ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    if cs >= 100:
        secs += 1
        cs -= 100
    return f"{hrs}:{mins:02d}:{secs:02d}.{cs:02d}"


def _probe_duration(audio_path: Path) -> float:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    try:
        return float(res.stdout.strip())
    except Exception:
        return 0.0


async def _synthesize_chunk(
    text: str, voice: str, rate_str: str, out_mp3: Path
) -> List[Tuple[float, float, str]]:
    """Synthesize one text chunk and collect WordBoundary (offset_sec, dur_sec, word)."""
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            async def _run() -> List[Tuple[float, float, str]]:
                communicate = edge_tts.Communicate(
                    text=text, voice=voice, rate=rate_str, boundary="WordBoundary"
                )
                boundaries: List[Tuple[float, float, str]] = []
                with out_mp3.open("wb") as f:
                    async for chunk in communicate.stream():
                        ctype = chunk.get("type")
                        if ctype == "audio":
                            f.write(chunk["data"])
                        elif ctype == "WordBoundary":
                            offset_sec = chunk["offset"] / 10_000_000.0
                            dur_sec = chunk["duration"] / 10_000_000.0
                            boundaries.append((offset_sec, dur_sec, chunk["text"]))
                return boundaries

            return await asyncio.wait_for(_run(), timeout=90)
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                await asyncio.sleep(2 * (attempt + 1))
    raise RuntimeError(f"edge-tts failed after 3 attempts: {last_err}")


def _concat_mp3_files(mp3_files: List[Path], out_mp3: Path) -> None:
    if len(mp3_files) == 1:
        out_mp3.write_bytes(mp3_files[0].read_bytes())
        return
    list_file = out_mp3.with_suffix(".concat.txt")
    list_file.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in mp3_files),
        encoding="utf-8",
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(out_mp3),
        ],
        capture_output=True,
        check=True,
        timeout=300,
    )


def _rate_pct_to_str(pct: int, max_up: int = 10, min_down: int = -10) -> str:
    pct = max(min_down, min(max_up, pct))
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


def _build_atempo_chain(tempo: float) -> str:
    """Build valid FFmpeg atempo filter chain (each stage 0.5..2.0)."""
    stages: List[str] = []
    remaining = max(0.5, float(tempo))
    while remaining > 2.0:
        stages.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        stages.append("atempo=0.5")
        remaining /= 0.5
    stages.append(f"atempo={remaining:.4f}")
    return ",".join(stages)


def _apply_gentle_atempo(
    audio_path: Path,
    total_duration: float,
    boundaries: List[Tuple[float, float, str]],
    target_sec: float = 75.0,
) -> Tuple[List[Tuple[float, float, str]], float]:
    """Only used when a Short exceeds 80s: gently speed up audio to fit <= 75s without clipping."""
    tempo = total_duration / max(1.0, target_sec)
    if tempo <= 1.005:
        return boundaries, total_duration
    tmp_out = audio_path.with_suffix(".atempo.mp3")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(audio_path),
            "-filter:a",
            _build_atempo_chain(tempo),
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(tmp_out),
        ],
        capture_output=True,
        check=True,
        timeout=180,
    )
    tmp_out.replace(audio_path)
    new_dur = _probe_duration(audio_path) or (total_duration / tempo)
    scaled_bounds = [(off / tempo, dur / tempo, w) for off, dur, w in boundaries]
    return scaled_bounds, new_dur


def _load_pil_font(language: str, size: int):
    font_path = resolve_font_for_language(language, weight="bold")
    try:
        if font_path and Path(font_path).exists():
            return ImageFont.truetype(font_path, size)
    except Exception:
        pass
    return None


def _measure_px(text: str, font_obj, font_size: int) -> float:
    if font_obj is not None:
        try:
            return float(font_obj.getlength(text))
        except Exception:
            pass
    # Conservative fallback estimate
    return len(text) * font_size * 0.65


def fit_text_to_safe_box(
    text: str,
    language: str,
    base_font_size: int,
    max_box_px: int,
    max_lines: int = 2,
) -> Tuple[str, int]:
    """
    Wrap text into <= max_lines within max_box_px (<= 80% frame width),
    dynamically down-scaling font size if any line still exceeds max_box_px.
    Returns (ass_wrapped_text_with_\\N, effective_font_size).
    """
    clean = re.sub(r"\s+", " ", (text or "").replace("{", "").replace("}", "")).strip()
    if not clean:
        return "", base_font_size

    is_cjk_no_space = language == "ja" and " " not in clean
    for fs in range(base_font_size, 26, -4):
        font_obj = _load_pil_font(language, fs)
        if _measure_px(clean, font_obj, fs) <= max_box_px:
            return clean, fs

        if max_lines >= 2:
            if is_cjk_no_space:
                mid = max(1, len(clean) // 2)
                l1, l2 = clean[:mid], clean[mid:]
            else:
                words = clean.split()
                if len(words) >= 2:
                    best_split = 1
                    best_diff = float("inf")
                    for idx in range(1, len(words)):
                        a = " ".join(words[:idx])
                        b = " ".join(words[idx:])
                        diff = abs(_measure_px(a, font_obj, fs) - _measure_px(b, font_obj, fs))
                        if diff < best_diff:
                            best_diff = diff
                            best_split = idx
                    l1 = " ".join(words[:best_split])
                    l2 = " ".join(words[best_split:])
                else:
                    l1, l2 = clean, ""

            if (
                _measure_px(l1, font_obj, fs) <= max_box_px
                and _measure_px(l2, font_obj, fs) <= max_box_px
            ):
                return (f"{l1}\\N{l2}" if l2 else l1), fs

    # Final safety downscale
    return clean, 28


def synthesize_voice_and_subtitles(
    scenes: List[Dict[str, str]],
    voice: str,
    format_type: str,
    language: str,
    work_dir: Path,
) -> Tuple[Path, Path, List[TimedScene], float]:
    """
    Synthesize full narration with sentence-safe chunking, calibrate speed (-18% to +10%
    for Shorts) to stay within natural target bounds, and build safe-zone .ass subtitles.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    spec = FORMAT_SPECS[format_type]
    full_text = " ".join(s["narration"].strip() for s in scenes if s.get("narration"))
    chunks = _split_text_sentence_safe(full_text, max_chars=2400)

    rate_pct = 0
    max_up = 10
    min_down = -10
    best_audio = work_dir / "voice_raw.mp3"
    all_boundaries: List[Tuple[float, float, str]] = []
    total_duration = 0.0

    for attempt in range(3):
        rate_str = _rate_pct_to_str(rate_pct, max_up=max_up, min_down=min_down)
        chunk_paths: List[Path] = []
        combined_boundaries: List[Tuple[float, float, str]] = []
        running_offset = 0.0

        for idx, chunk_text in enumerate(chunks):
            c_path = work_dir / f"chunk_{attempt}_{idx}.mp3"
            bounds = asyncio.run(_synthesize_chunk(chunk_text, voice, rate_str, c_path))
            c_dur = _probe_duration(c_path)
            for off, dur, word in bounds:
                combined_boundaries.append((running_offset + off, dur, word))
            running_offset += c_dur
            chunk_paths.append(c_path)

        _concat_mp3_files(chunk_paths, best_audio)
        total_duration = _probe_duration(best_audio) or running_offset
        all_boundaries = combined_boundaries

        if spec.min_duration <= total_duration <= spec.max_duration:
            break
        if attempt < 2 and total_duration > 0:
            ratio = total_duration / spec.target_duration
            # Combine previous rate adjustment with remaining ratio
            needed_pct = int(round(((1.0 + rate_pct / 100.0) * ratio - 1.0) * 100))
            new_rate = max(min_down, min(max_up, needed_pct))
            if new_rate == rate_pct:
                break
            rate_pct = new_rate

    # Only if a Short still exceeds 80s after natural TTS, gently apply atempo to fit within 75s
    if format_type == "short" and total_duration > spec.max_duration:
        all_boundaries, total_duration = _apply_gentle_atempo(
            best_audio, total_duration, all_boundaries, target_sec=75.0
        )

    timed_scenes: List[TimedScene] = []
    total_chars = max(1, sum(len(s["narration"]) for s in scenes))
    cursor = 0.0
    for idx, s in enumerate(scenes):
        share = len(s["narration"]) / total_chars
        dur = total_duration * share
        end = total_duration if idx == len(scenes) - 1 else cursor + dur
        timed_scenes.append(
            TimedScene(
                index=idx,
                narration=s["narration"],
                visual_prompt=s["visual_prompt"],
                start_sec=cursor,
                end_sec=end,
                fact_badge=str(s.get("fact_badge", "")).strip(),
            )
        )
        cursor = end

    ass_path = work_dir / "subtitles.ass"
    _write_ass_subtitles(
        ass_path=ass_path,
        boundaries=all_boundaries,
        timed_scenes=timed_scenes,
        width=spec.width,
        height=spec.height,
        language=language,
    )
    return best_audio, ass_path, timed_scenes, total_duration


def _group_boundaries(
    boundaries: List[Tuple[float, float, str]],
    is_portrait: bool,
    language: str,
) -> List[Tuple[float, float, str]]:
    """Group word boundaries into fast, punchy 1-3 word portrait or 2-line landscape caption slices."""
    is_cjk = language in {"ja", "ko"}
    max_words = 3 if is_portrait else 7
    max_chars = (12 if is_cjk else 20) if is_portrait else (24 if is_cjk else 46)
    sep = "" if language == "ja" else " "

    groups: List[Tuple[float, float, str]] = []
    cur: List[Tuple[float, float, str]] = []
    cur_len = 0

    for off, dur, word in boundaries:
        w = word.replace("{", "").replace("}", "").strip()
        if not w:
            continue
        if is_cjk and len(w) > max_chars:
            if cur:
                start = cur[0][0]
                end = max(start + 0.25, cur[-1][0] + cur[-1][1] + 0.05)
                groups.append((start, end, sep.join(x[2] for x in cur)))
                cur, cur_len = [], 0
            parts = [w[i : i + max_chars] for i in range(0, len(w), max_chars)]
            sub_dur = max(0.25, dur / len(parts))
            for idx, part in enumerate(parts):
                s_p = off + idx * sub_dur
                groups.append((s_p, s_p + sub_dur, part))
            continue

        add_len = len(w) + (1 if (cur and sep) else 0)
        if cur and (len(cur) >= max_words or cur_len + add_len > max_chars):
            start = cur[0][0]
            end = max(start + 0.25, cur[-1][0] + cur[-1][1] + 0.05)
            groups.append((start, end, sep.join(x[2] for x in cur)))
            cur = []
            cur_len = 0
        cur.append((off, dur, w))
        cur_len += add_len

    if cur:
        start = cur[0][0]
        end = max(start + 0.25, cur[-1][0] + cur[-1][1] + 0.05)
        groups.append((start, end, sep.join(x[2] for x in cur)))
    return groups


def _write_ass_subtitles(
    ass_path: Path,
    boundaries: List[Tuple[float, float, str]],
    timed_scenes: List[TimedScene],
    width: int,
    height: int,
    language: str,
) -> None:
    is_portrait = height > width
    is_cjk = language in {"ja", "ko"}
    base_font_size = (62 if is_cjk else 70) if is_portrait else 52
    margin_l = 100 if is_portrait else 192
    margin_r = 215 if is_portrait else 192
    margin_v = 540 if is_portrait else 72
    # Strictly cap bounding box to min(80% of frame width, width - margin_l - margin_r)
    safe_box_px = min(int(width * 0.80), width - margin_l - margin_r)

    font_name = "Noto Sans CJK JP" if language == "ja" else (
        "Noto Sans CJK KR" if language == "ko" else "Montserrat"
    )
    gold_ass = "&H0037AFD4"
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{base_font_size},&H00FFFFFF,{gold_ass},&H000B0C10,&H90000000,-1,0,0,0,100,100,0,0,1,6,2,2,{margin_l},{margin_r},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines: List[str] = [header]

    def _highlight_numbers_ass(txt: str) -> str:
        """Highlight digits/years/percentages in Antique Gold for higher visual retention."""
        return re.sub(
            r"(\d+(?:[.,]\d+)?%?)",
            r"{\\c&H0037AFD4&}\1{\\c&H00FFFFFF&}",
            txt,
        )

    def _emit_dialogue(s_t: float, e_t: float, raw_txt: str) -> None:
        wrapped, eff_fs = fit_text_to_safe_box(
            raw_txt, language, base_font_size, safe_box_px, max_lines=2
        )
        if not wrapped:
            return
        styled = _highlight_numbers_ass(wrapped)
        fs_tag = f"\\fs{eff_fs}" if eff_fs != base_font_size else ""
        pop_tag = "\\fscx92\\fscy92\\t(0,65,\\fscx100\\fscy100)" if is_portrait else ""
        prefix = f"{{{fs_tag}{pop_tag}}}" if (fs_tag or pop_tag) else ""
        lines.append(
            f"Dialogue: 0,{_format_ass_time(s_t)},{_format_ass_time(e_t)},Default,,0,0,0,,{prefix}{styled}\n"
        )

    def _clamp_to_scene_window(s_t: float, e_t: float) -> Tuple[float, float]:
        """Prevent subtitle lines from bleeding/rolling across visual scene transitions."""
        if not timed_scenes:
            return s_t, e_t
        for sc in timed_scenes:
            if sc.start_sec <= s_t < sc.end_sec:
                capped_end = min(e_t, max(s_t + 0.12, sc.end_sec - 0.02))
                return s_t, capped_end
        return s_t, e_t

    if boundaries:
        for start, end, txt in _group_boundaries(boundaries, is_portrait, language):
            cs, ce = _clamp_to_scene_window(start, end)
            _emit_dialogue(cs, ce, txt)
    else:
        max_words = 5 if is_portrait else 8
        max_cjk = 16 if is_portrait else 24
        for sc in timed_scenes:
            clean = sc.narration.replace("\n", " ").replace("{", "").replace("}", "").strip()
            if not clean:
                continue
            if language == "ja" and " " not in clean:
                slices = [clean[i : i + max_cjk] for i in range(0, len(clean), max_cjk)]
            else:
                words = clean.split()
                slices = [" ".join(words[i : i + max_words]) for i in range(0, len(words), max_words)]
            step = max(0.3, (sc.end_sec - sc.start_sec) / len(slices))
            for idx, txt in enumerate(slices):
                s_t = sc.start_sec + idx * step
                e_t = sc.end_sec - 0.02 if idx == len(slices) - 1 else min(sc.end_sec - 0.02, s_t + step)
                _emit_dialogue(s_t, max(s_t + 0.12, e_t), txt)

    ass_path.write_text("".join(lines), encoding="utf-8")
