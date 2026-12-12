"""High-CTR Thumbnail Generator (1920x1080) in Dark Obsidian & Antique Gold."""

from __future__ import annotations

from pathlib import Path
from typing import Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from engine.config import (
    THEME_GOLD_RGB,
    THEME_OBSIDIAN_RGB,
    THEME_TEXT_RGB,
    resolve_font_for_language,
)
from engine.media_fetcher import MediaFetcher


def generate_thumbnail(
    fetcher: MediaFetcher,
    visual_prompt: str,
    thumbnail_text: str,
    brand_name: str,
    language: str,
    out_path: Path,
) -> Path:
    """Create a 1920x1080 high-CTR Relic Archive thumbnail."""
    width, height = 1920, 1080
    bg_path = out_path.with_suffix(".bg.png")
    thumb_prompt = (
        f"{visual_prompt}, epic mysterious ancient artifact focal point on the right, "
        "high contrast dark obsidian shadows on the left, antique gold glow"
    )
    fetcher.fetch_scene_image(thumb_prompt, bg_path, width, height, language=language)

    with Image.open(bg_path) as base:
        img = base.convert("RGBA")

    # Dark vignette & left-side gradient for crisp text readability
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_ov = ImageDraw.Draw(overlay)
    for x in range(width):
        alpha = int(215 * max(0.0, 1.0 - (x / (width * 0.72))))
        draw_ov.line([(x, 0), (x, height)], fill=(*THEME_OBSIDIAN_RGB, alpha))
    # Subtle top/bottom vignette
    for y in range(180):
        a = int(160 * (1 - y / 180))
        draw_ov.line([(0, y), (width, y)], fill=(*THEME_OBSIDIAN_RGB, a))
        draw_ov.line([(0, height - 1 - y), (width, height - 1 - y)], fill=(*THEME_OBSIDIAN_RGB, a))

    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)

    # Antique Gold frame accent
    draw.rectangle((28, 28, width - 28, height - 28), outline=(*THEME_GOLD_RGB, 210), width=6)

    font_path = resolve_font_for_language(language, weight="black")
    try:
        main_font = ImageFont.truetype(font_path, 138)
        badge_font = ImageFont.truetype(font_path, 42)
    except Exception:
        main_font = ImageFont.load_default()
        badge_font = ImageFont.load_default()

    # Brand badge
    draw.rectangle((86, 86, 86 + 520, 154), fill=(*THEME_GOLD_RGB, 240))
    draw.text((110, 96), brand_name.upper(), font=badge_font, fill=(*THEME_OBSIDIAN_RGB, 255))

    # 2-3 word high-CTR title on the left
    words = (thumbnail_text or "LOST RELIC").strip().split()
    lines = [" ".join(words[:2])]
    if len(words) > 2:
        lines.append(" ".join(words[2:4]))

    y_cursor = 320
    for idx, line in enumerate(lines):
        color: Tuple[int, int, int, int] = (
            (*THEME_GOLD_RGB, 255) if idx == 0 else (*THEME_TEXT_RGB, 255)
        )
        # Drop shadow
        draw.text((98, y_cursor + 8), line, font=main_font, fill=(0, 0, 0, 235))
        draw.text((90, y_cursor), line, font=main_font, fill=color)
        y_cursor += 165

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path, format="JPEG", quality=93, optimize=True)
    bg_path.unlink(missing_ok=True)
    return out_path
