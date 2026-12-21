"""High-CTR Thumbnail Generator (1920x1080) with anti-repetition themes and mobile-legible typography."""

from __future__ import annotations

import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from engine.config import (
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
    composition: str  # "left_text" | "right_text" | "bottom_center" | "top_left_bar"
    prompt_hint: str
    draw_border: bool


THUMBNAIL_PRESETS: List[ThumbnailTheme] = [
    ThumbnailTheme(
        name="obsidian_gold_left",
        shadow_rgb=THEME_OBSIDIAN_RGB,
        accent_rgb=THEME_GOLD_RGB,
        secondary_rgb=THEME_TEXT_RGB,
        composition="left_text",
        prompt_hint=(
            "ONE single dominant ancient artifact or monolith focal point on the right third, "
            "clean dark negative space on the left, dramatic antique gold rim lighting"
        ),
        draw_border=True,
    ),
    ThumbnailTheme(
        name="crimson_amber_right",
        shadow_rgb=(18, 10, 12),
        accent_rgb=(255, 188, 66),
        secondary_rgb=(255, 245, 232),
        composition="right_text",
        prompt_hint=(
            "ONE bold isolated mysterious stone relic on the left third, "
            "clean uncluttered deep crimson-charcoal shadows on the right, dramatic amber spotlight"
        ),
        draw_border=False,
    ),
    ThumbnailTheme(
        name="cobalt_myth_bottom",
        shadow_rgb=(8, 16, 28),
        accent_rgb=(86, 242, 236),
        secondary_rgb=(255, 255, 255),
        composition="bottom_center",
        prompt_hint=(
            "ONE monumental ancient structure centered in upper half under dramatic cyan moonlight, "
            "deep moody cobalt mist across the bottom third, zero clutter"
        ),
        draw_border=False,
    ),
    ThumbnailTheme(
        name="emerald_bronze_top",
        shadow_rgb=(9, 17, 15),
        accent_rgb=(240, 206, 98),
        secondary_rgb=(236, 252, 244),
        composition="top_left_bar",
        prompt_hint=(
            "ONE ultra-sharp ancient relic glowing in bronze light on the lower right, "
            "clean moody dark emerald-slate shadows across the upper left, zero small background clutter"
        ),
        draw_border=True,
    ),
]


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


def _apply_directional_scrim(
    img: Image.Image, theme: ThumbnailTheme, width: int, height: int
) -> Image.Image:
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_ov = ImageDraw.Draw(overlay)
    sr, sg, sb = theme.shadow_rgb

    if theme.composition == "right_text":
        for x in range(width):
            ratio = max(0.0, (x - width * 0.25) / (width * 0.75))
            alpha = int(225 * ratio)
            draw_ov.line([(x, 0), (x, height)], fill=(sr, sg, sb, alpha))
    elif theme.composition == "bottom_center":
        for y in range(height):
            ratio = max(0.0, (y - height * 0.35) / (height * 0.65))
            alpha = int(232 * ratio)
            draw_ov.line([(0, y), (width, y)], fill=(sr, sg, sb, alpha))
    else:
        for x in range(width):
            alpha = int(220 * max(0.0, 1.0 - (x / (width * 0.70))))
            draw_ov.line([(x, 0), (x, height)], fill=(sr, sg, sb, alpha))
        for y in range(160):
            a = int(155 * (1 - y / 160))
            draw_ov.line([(0, y), (width, y)], fill=(sr, sg, sb, a))
            draw_ov.line([(0, height - 1 - y), (width, height - 1 - y)], fill=(sr, sg, sb, a))

    return Image.alpha_composite(img, overlay)


def generate_thumbnail(
    fetcher: MediaFetcher,
    visual_prompt: str,
    thumbnail_text: str,
    brand_name: str,
    language: str,
    out_path: Path,
    variation_seed: Optional[int] = None,
) -> Path:
    """Create a 1920x1080 high-CTR Relic Archive thumbnail with anti-repetition themes & mobile readability."""
    width, height = 1920, 1080
    if variation_seed is None:
        seed_val = zlib.crc32(f"{language}:{visual_prompt}:{thumbnail_text}".encode("utf-8"))
    else:
        seed_val = abs(int(variation_seed))
    theme = THUMBNAIL_PRESETS[seed_val % len(THUMBNAIL_PRESETS)]

    bg_path = out_path.with_suffix(".bg.png")
    thumb_prompt = (
        f"{visual_prompt}, {theme.prompt_hint}, high contrast dramatic cinema lighting, "
        f"no tiny objects, {STRICT_NO_HUMAN_SUFFIX}"
    )
    fetcher.fetch_scene_image(thumb_prompt, bg_path, width, height, language=language)

    with Image.open(bg_path) as base:
        img = base.convert("RGBA")

    img = _apply_directional_scrim(img, theme, width, height)
    draw = ImageDraw.Draw(img)

    if theme.draw_border:
        draw.rectangle((26, 26, width - 26, height - 26), outline=(*theme.accent_rgb, 200), width=5)

    font_path = resolve_font_for_language(language, weight="black")

    def _font(sz: int):
        try:
            return ImageFont.truetype(font_path, sz)
        except Exception:
            return ImageFont.load_default()

    # Sleek, subtle brand pill so it never overpowers the 2-4 word hook
    badge_text = brand_name.upper() if language not in {"ja", "ko"} else brand_name
    badge_wrapped, badge_fs = fit_text_to_safe_box(badge_text, language, 32, 520, max_lines=1)
    badge_font = _font(badge_fs)
    try:
        badge_w = int(badge_font.getlength(badge_wrapped))
    except Exception:
        badge_w = 420

    if theme.composition == "right_text":
        bx = width - 90 - max(220, badge_w + 44)
        by = 82
    elif theme.composition == "bottom_center":
        bx = 84
        by = 72
    else:
        bx = 86
        by = 82

    draw.rectangle((bx, by, bx + max(220, badge_w + 44), by + 58), fill=(*theme.accent_rgb, 238))
    draw.text((bx + 22, by + 11), badge_wrapped, font=badge_font, fill=(*theme.shadow_rgb, 255))

    # Bold 2-4 word complementary curiosity-gap headline with thick stroke & deep drop shadow
    clean_thumb_text = _limit_thumbnail_words(thumbnail_text, language)
    display_text = clean_thumb_text.upper() if language not in {"ja", "ko"} else clean_thumb_text
    max_box = 1520 if theme.composition == "bottom_center" else 1120
    wrapped, main_fs = fit_text_to_safe_box(
        display_text,
        language,
        base_font_size=154 if theme.composition != "bottom_center" else 138,
        max_box_px=max_box,
        max_lines=2,
    )
    main_font = _font(main_fs)
    lines = [ln.strip() for ln in wrapped.split("\\N") if ln.strip()][:2]

    if theme.composition == "bottom_center":
        total_h = len(lines) * int(main_fs * 1.24)
        y_cursor = height - 95 - total_h
    else:
        y_cursor = 270

    # Optional vertical accent bar on top_left_bar preset
    if theme.composition == "top_left_bar" and lines:
        bar_h = max(140, len(lines) * int(main_fs * 1.24))
        draw.rectangle((72, y_cursor + 6, 88, y_cursor + bar_h), fill=(*theme.accent_rgb, 255))

    for idx, line in enumerate(lines):
        color: Tuple[int, int, int, int] = (
            (*theme.accent_rgb, 255) if idx == 0 else (*theme.secondary_rgb, 255)
        )
        try:
            lw = int(main_font.getlength(line))
        except Exception:
            lw = 700
        if theme.composition == "right_text":
            lx = max(90, width - 90 - lw)
        elif theme.composition == "bottom_center":
            lx = max(70, (width - lw) // 2)
        elif theme.composition == "top_left_bar":
            lx = 114
        else:
            lx = 90

        # Multi-pass drop shadow for crisp mobile-screen separation
        draw.text((lx + 10, y_cursor + 12), line, font=main_font, fill=(0, 0, 0, 245))
        draw.text(
            (lx, y_cursor),
            line,
            font=main_font,
            fill=color,
            stroke_width=6,
            stroke_fill=(0, 0, 0, 255),
        )
        y_cursor += int(main_fs * 1.24)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path, format="JPEG", quality=93, optimize=True)
    bg_path.unlink(missing_ok=True)
    return out_path
