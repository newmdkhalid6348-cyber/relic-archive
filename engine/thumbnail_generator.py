"""High-CTR Thumbnail Generator (1920x1080) with dynamic safe-zone typography."""

from __future__ import annotations

from pathlib import Path
from typing import Tuple

from PIL import Image, ImageDraw, ImageFont

from engine.config import (
    THEME_GOLD_RGB,
    THEME_OBSIDIAN_RGB,
    THEME_TEXT_RGB,
    resolve_font_for_language,
)
from engine.media_fetcher import MediaFetcher, STRICT_NO_HUMAN_SUFFIX
from engine.voice_synthesizer import fit_text_to_safe_box


def generate_thumbnail(
    fetcher: MediaFetcher,
    visual_prompt: str,
    thumbnail_text: str,
    brand_name: str,
    language: str,
    out_path: Path,
) -> Path:
    """Create a 1920x1080 high-CTR Relic Archive thumbnail with safe-zone down-scaling."""
    width, height = 1920, 1080
    bg_path = out_path.with_suffix(".bg.png")
    thumb_prompt = (
        f"{visual_prompt}, epic mysterious ancient artifact focal point on the right, "
        "high contrast dark obsidian shadows on the left, bright antique gold rim glow, "
        f"{STRICT_NO_HUMAN_SUFFIX}"
    )
    fetcher.fetch_scene_image(thumb_prompt, bg_path, width, height, language=language)

    with Image.open(bg_path) as base:
        img = base.convert("RGBA")

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_ov = ImageDraw.Draw(overlay)
    for x in range(width):
        alpha = int(215 * max(0.0, 1.0 - (x / (width * 0.72))))
        draw_ov.line([(x, 0), (x, height)], fill=(*THEME_OBSIDIAN_RGB, alpha))
    for y in range(180):
        a = int(160 * (1 - y / 180))
        draw_ov.line([(0, y), (width, y)], fill=(*THEME_OBSIDIAN_RGB, a))
        draw_ov.line([(0, height - 1 - y), (width, height - 1 - y)], fill=(*THEME_OBSIDIAN_RGB, a))

    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)

    draw.rectangle((28, 28, width - 28, height - 28), outline=(*THEME_GOLD_RGB, 210), width=6)

    font_path = resolve_font_for_language(language, weight="black")

    def _font(sz: int):
        try:
            return ImageFont.truetype(font_path, sz)
        except Exception:
            return ImageFont.load_default()

    # Brand badge auto-sized tightly around text inside left panel
    badge_text = brand_name.upper() if language not in {"ja", "ko"} else brand_name
    badge_wrapped, badge_fs = fit_text_to_safe_box(badge_text, language, 40, 620, max_lines=1)
    badge_font = _font(badge_fs)
    try:
        badge_w = int(badge_font.getlength(badge_wrapped))
    except Exception:
        badge_w = 560
    draw.rectangle((86, 86, 86 + max(260, badge_w + 52), 154), fill=(*THEME_GOLD_RGB, 245))
    draw.text((112, 98), badge_wrapped, font=badge_font, fill=(*THEME_OBSIDIAN_RGB, 255))

    # Dynamic safe-zone down-scaled 2-4 word curiosity-gap headline with crisp stroke
    thumb_words = (thumbnail_text or "LOST RELIC").strip().split()
    clean_thumb_text = " ".join(thumb_words[:4]) if len(thumb_words) > 4 else " ".join(thumb_words)
    wrapped, main_fs = fit_text_to_safe_box(
        clean_thumb_text or "LOST RELIC",
        language,
        base_font_size=142,
        max_box_px=1120,
        max_lines=2,
    )
    main_font = _font(main_fs)
    lines = wrapped.split("\\N")

    y_cursor = 300
    for idx, line in enumerate(lines[:2]):
        color: Tuple[int, int, int, int] = (
            (*THEME_GOLD_RGB, 255) if idx == 0 else (*THEME_TEXT_RGB, 255)
        )
        draw.text((98, y_cursor + 10), line, font=main_font, fill=(0, 0, 0, 235))
        draw.text(
            (90, y_cursor),
            line,
            font=main_font,
            fill=color,
            stroke_width=4,
            stroke_fill=(0, 0, 0, 255),
        )
        y_cursor += int(main_fs * 1.28)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out_path, format="JPEG", quality=93, optimize=True)
    bg_path.unlink(missing_ok=True)
    return out_path
