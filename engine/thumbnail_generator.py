"""High-CTR Thumbnail Generator (1920x1080) with anti-repetition tracking and FB/YT centered safe-zone."""

from __future__ import annotations

import hashlib
import json
import re
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from engine.config import (
    RECENT_THUMBNAILS_PATH,
    THEME_GOLD_RGB,
    THEME_OBSIDIAN_RGB,
    THEME_TEXT_RGB,
    resolve_font_for_language,
)
from engine.media_fetcher import MediaFetcher, STRICT_NO_HUMAN_SUFFIX
from engine.voice_synthesizer import fit_text_to_safe_box


@dataclass(frozen=True)
class ThumbnailTheme:
    name: str
    shadow_rgb: Tuple[int, int, int]
    accent_rgb: Tuple[int, int, int]
    secondary_rgb: Tuple[int, int, int]
    composition: str  # "center_band" | "center_lower" | "center_upper" | "center_frame"
    prompt_hint: str
    draw_border: bool


THUMBNAIL_PRESETS: List[ThumbnailTheme] = [
    ThumbnailTheme(
        name="obsidian_gold_center",
        shadow_rgb=THEME_OBSIDIAN_RGB,
        accent_rgb=THEME_GOLD_RGB,
        secondary_rgb=THEME_TEXT_RGB,
        composition="center_band",
        prompt_hint=(
            "ONE single dominant ancient artifact or monolith centered in dramatic perspective, "
            "clean moody dark obsidian vignette around all sides, antique gold rim lighting"
        ),
        draw_border=True,
    ),
    ThumbnailTheme(
        name="crimson_amber_center",
        shadow_rgb=(18, 10, 12),
        accent_rgb=(255, 188, 66),
        secondary_rgb=(255, 245, 232),
        composition="center_lower",
        prompt_hint=(
            "ONE bold isolated mysterious stone relic glowing above dark crimson-charcoal shadows, "
            "clean uncluttered background, dramatic amber spotlight"
        ),
        draw_border=False,
    ),
    ThumbnailTheme(
        name="cobalt_myth_center",
        shadow_rgb=(8, 16, 28),
        accent_rgb=(86, 242, 236),
        secondary_rgb=(255, 255, 255),
        composition="center_band",
        prompt_hint=(
            "ONE monumental ancient structure centered under dramatic cyan moonlight, "
            "deep moody cobalt mist, zero small clutter"
        ),
        draw_border=False,
    ),
    ThumbnailTheme(
        name="emerald_bronze_center",
        shadow_rgb=(9, 17, 15),
        accent_rgb=(240, 206, 98),
        secondary_rgb=(236, 252, 244),
        composition="center_frame",
        prompt_hint=(
            "ONE ultra-sharp ancient relic glowing in bronze light, "
            "clean moody dark emerald-slate shadows, zero small background clutter"
        ),
        draw_border=True,
    ),
]

_ANTI_WATERMARK_PROMPT_SUFFIX = (
    "no third-party logos, no National Geographic yellow border, no magazine frame, "
    "no stock site watermarks, no corner stamps"
)

_THUMB_HOOK_VARIANTS: Dict[str, List[str]] = {
    "en": ["12,000 YEARS OLD?", "IMPOSSIBLE DESIGN", "BURIED SECRET", "FORBIDDEN RELIC", "UNEXPLAINED FIND", "LOST EVIDENCE"],
    "es": ["¿12.000 AÑOS?", "DISEÑO IMPOSIBLE", "SECRETO OCULTO", "RELIQUIA PROHIBIDA", "HALLAZGO IMPOSIBLE", "RASTRO PERDIDO"],
    "de": ["UNMÖGLICHER FUND?", "12.000 JAHRE ALT", "GEHEIMES RELIKT", "VERBOTENE SPUR", "RÄTSELHAFTER BAU", "VERLORENES WISSEN"],
    "fr": ["12 000 ANS ?", "ÉNIGME INTERDITE", "SECRET ENFOUI", "RELIQUE IMPOSSIBLE", "VESTIGE OUBLIÉ", "PREUVE CACHÉE"],
    "pt": ["12.000 ANOS?", "ENIGMA PROIBIDO", "SEGREDO ENTERRADO", "RELÍQUIA IMPOSSÍVEL", "MISTÉRIO OCULTO", "PROVA PERDIDA"],
    "ja": ["1万2千年前の謎", "説明不能の遺物", "封印された真実", "禁断のオーパーツ", "失われた証拠", "消された歴史"],
    "ko": ["1만2천 년의 비밀", "불가능한 유물", "봉인된 진실", "금지된 고대 기술", "사라진 증거", "지워진 역사"],
}

_BG_MODIFIER_VARIATIONS = [
    "wide atmospheric shot, low angle",
    "macro dramatic close-up, volumetric fog",
    "symmetrical temple corridor depth view",
    "overhead dusk light beam illuminating stone carving",
]

_HISTORY_MAX_ITEMS = 30
_HISTORY_WINDOW_DAYS = 10
_HISTORY_PER_LANG_LIMIT = 10


def _norm_hook_key(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _compute_image_hash(img_path: Path) -> str:
    try:
        with Image.open(img_path) as im:
            small = im.convert("L").resize((32, 32))
            return hashlib.sha256(small.tobytes()).hexdigest()[:16]
    except Exception:
        return hashlib.sha256(img_path.read_bytes()).hexdigest()[:16]


def _load_recent_thumbnails(history_path: Path = RECENT_THUMBNAILS_PATH) -> List[Dict[str, Any]]:
    if not history_path.exists():
        return []
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def _save_recent_thumbnails(
    entries: List[Dict[str, Any]], history_path: Path = RECENT_THUMBNAILS_PATH
) -> None:
    try:
        history_path.parent.mkdir(parents=True, exist_ok=True)
        trimmed = entries[-_HISTORY_MAX_ITEMS:]
        tmp = history_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(trimmed, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(history_path)
    except Exception:
        pass


def _recent_window_entries(
    entries: List[Dict[str, Any]],
    language: str,
    now_utc: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    now = now_utc or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=_HISTORY_WINDOW_DAYS)
    matched: List[Dict[str, Any]] = []
    for item in entries:
        if item.get("language") != language:
            continue
        ts_raw = str(item.get("ts_utc") or "")
        try:
            ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        except Exception:
            ts = now
        if ts >= cutoff:
            matched.append(item)
    return matched[-_HISTORY_PER_LANG_LIMIT:]


def _pick_non_repeating_hook(
    raw_text: str,
    language: str,
    recent_entries: List[Dict[str, Any]],
) -> str:
    """Prevent reusing the exact same thumbnail hook text used in the last 10 videos (7-10 days)."""
    used_hooks = {_norm_hook_key(str(e.get("hook_text", ""))) for e in recent_entries if e.get("hook_text")}
    base = _limit_thumbnail_words(raw_text, language)
    if _norm_hook_key(base) not in used_hooks:
        return base
    variants = _THUMB_HOOK_VARIANTS.get(language, _THUMB_HOOK_VARIANTS["en"])
    for cand in variants:
        if _norm_hook_key(cand) not in used_hooks:
            return cand
    return base


def _limit_thumbnail_words(raw_text: str, language: str) -> str:
    """Enforce strictly 2-4 punchy complementary words (or <= 12 chars for unspaced ja/ko)."""
    cleaned = " ".join((raw_text or "").strip().split())
    if not cleaned:
        return "LOST RELIC"
    words = cleaned.split()
    if len(words) > 4:
        cleaned = " ".join(words[:4])
    elif language in {"ja", "ko"} and len(words) == 1 and len(cleaned) > 12:
        cleaned = cleaned[:12]
    return cleaned


def _apply_center_safe_scrim(
    img: Image.Image, theme: ThumbnailTheme, width: int, height: int
) -> Image.Image:
    """Apply a balanced dark center-focus scrim so centered text pops cleanly on YouTube and Facebook."""
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_ov = ImageDraw.Draw(overlay)
    sr, sg, sb = theme.shadow_rgb

    if theme.composition == "center_lower":
        for y in range(height):
            ratio = max(0.0, (y - height * 0.25) / (height * 0.75))
            alpha = int(205 * ratio)
            draw_ov.line([(0, y), (width, y)], fill=(sr, sg, sb, alpha))
    else:
        # Smooth radial-style horizontal + vertical dark vignette preserving focal glow
        for y in range(height):
            dist_y = abs(y - height * 0.5) / (height * 0.5)
            alpha_y = int(145 + 75 * (dist_y ** 1.4)) if dist_y > 0.35 else int(130 + 35 * (1 - dist_y))
            draw_ov.line([(0, y), (width, y)], fill=(sr, sg, sb, min(225, alpha_y)))

    return Image.alpha_composite(img, overlay)


def generate_thumbnail(
    fetcher: MediaFetcher,
    visual_prompt: str,
    thumbnail_text: str,
    brand_name: str,
    language: str,
    out_path: Path,
    variation_seed: Optional[int] = None,
    history_path: Optional[Path] = None,
) -> Path:
    """
    Create a 1920x1080 high-CTR Relic Archive thumbnail with:
    - Anti-repetition tracking (background hash + exact hook text across last 10 videos / 10 days)
    - Third-party watermark/logo prompt defense
    - Centered 62% horizontal safe-zone typography (safe for YouTube 16:9 AND Facebook square/vertical grids)
    """
    width, height = 1920, 1080
    hist_file = history_path or RECENT_THUMBNAILS_PATH
    all_entries = _load_recent_thumbnails(hist_file)
    recent_lang = _recent_window_entries(all_entries, language)
    used_bg_hashes = {str(e.get("bg_hash", "")) for e in recent_lang if e.get("bg_hash")}
    used_themes = {str(e.get("theme", "")) for e in recent_lang[-2:]}

    if variation_seed is None:
        seed_val = zlib.crc32(f"{language}:{visual_prompt}:{thumbnail_text}".encode("utf-8"))
    else:
        seed_val = abs(int(variation_seed))

    # Avoid repeating the same theme used in the last 2 thumbnails
    theme = THUMBNAIL_PRESETS[seed_val % len(THUMBNAIL_PRESETS)]
    for offset in range(len(THUMBNAIL_PRESETS)):
        cand_theme = THUMBNAIL_PRESETS[(seed_val + offset) % len(THUMBNAIL_PRESETS)]
        if cand_theme.name not in used_themes:
            theme = cand_theme
            break

    bg_path = out_path.with_suffix(".bg.png")
    bg_hash = ""
    for attempt in range(3):
        mod_hint = _BG_MODIFIER_VARIATIONS[(seed_val + attempt) % len(_BG_MODIFIER_VARIATIONS)]
        thumb_prompt = (
            f"{visual_prompt}, {theme.prompt_hint}, {mod_hint}, high contrast dramatic cinema lighting, "
            f"no tiny objects, {_ANTI_WATERMARK_PROMPT_SUFFIX}, {STRICT_NO_HUMAN_SUFFIX}"
        )
        fetcher.fetch_scene_image(thumb_prompt, bg_path, width, height, language=language)
        bg_hash = _compute_image_hash(bg_path)
        if bg_hash not in used_bg_hashes:
            break

    with Image.open(bg_path) as base:
        img = base.convert("RGBA")

    img = _apply_center_safe_scrim(img, theme, width, height)
    draw = ImageDraw.Draw(img)

    if theme.draw_border:
        draw.rectangle((26, 26, width - 26, height - 26), outline=(*theme.accent_rgb, 195), width=5)

    font_path = resolve_font_for_language(language, weight="black")

    def _font(sz: int):
        try:
            return ImageFont.truetype(font_path, sz)
        except Exception:
            return ImageFont.load_default()

    # Centered safe-zone width: central 62% (1190px of 1920px -> x=365..1555)
    # Fits cleanly on YouTube 16:9 AND survives Facebook square/vertical grid cropping.
    safe_zone_w = int(width * 0.62)

    # Subtle brand pill centered above the hook inside the safe-zone
    badge_text = brand_name.upper() if language not in {"ja", "ko"} else brand_name
    badge_wrapped, badge_fs = fit_text_to_safe_box(badge_text, language, 30, 520, max_lines=1)
    badge_font = _font(badge_fs)
    try:
        badge_w = int(badge_font.getlength(badge_wrapped))
    except Exception:
        badge_w = 380
    pill_w = max(220, badge_w + 48)
    bx = (width - pill_w) // 2

    # Non-repeating 2-4 word complementary curiosity-gap headline
    clean_thumb_text = _pick_non_repeating_hook(thumbnail_text, language, recent_lang)
    display_text = clean_thumb_text.upper() if language not in {"ja", "ko"} else clean_thumb_text
    wrapped, main_fs = fit_text_to_safe_box(
        display_text,
        language,
        base_font_size=148,
        max_box_px=safe_zone_w,
        max_lines=2,
    )
    main_font = _font(main_fs)
    lines = [ln.strip() for ln in wrapped.split("\\N") if ln.strip()][:2]

    line_step = int(main_fs * 1.24)
    total_text_h = len(lines) * line_step
    if theme.composition == "center_lower":
        y_cursor = max(320, int(height * 0.56) - (total_text_h // 2))
    else:
        y_cursor = max(240, (height - total_text_h) // 2 + 18)

    by = max(84, y_cursor - 92)
    draw.rectangle((bx, by, bx + pill_w, by + 56), fill=(*theme.accent_rgb, 238))
    draw.text((bx + 24, by + 10), badge_wrapped, font=badge_font, fill=(*theme.shadow_rgb, 255))

    for idx, line in enumerate(lines):
        color: Tuple[int, int, int, int] = (
            (*theme.accent_rgb, 255) if idx == 0 else (*theme.secondary_rgb, 255)
        )
        try:
            lw = int(main_font.getlength(line))
        except Exception:
            lw = 700
        # Clamp strictly within central safe-zone bounds
        safe_left = (width - safe_zone_w) // 2
        lx = max(safe_left, (width - lw) // 2)

        # Multi-pass drop shadow + thick dark outline for mobile readability
        draw.text((lx + 10, y_cursor + 12), line, font=main_font, fill=(0, 0, 0, 245))
        draw.text(
            (lx, y_cursor),
            line,
            font=main_font,
            fill=color,
            stroke_width=7,
            stroke_fill=(0, 0, 0, 255),
        )
        y_cursor += line_step

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path, format="JPEG", quality=93, optimize=True)
    bg_path.unlink(missing_ok=True)

    # Record into anti-repetition tracking file
    all_entries.append(
        {
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "language": language,
            "theme": theme.name,
            "bg_hash": bg_hash,
            "hook_text": clean_thumb_text,
        }
    )
    _save_recent_thumbnails(all_entries, hist_file)
    return out_path
