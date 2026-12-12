"""Configuration, channel registry, font resolution, and staggered schedule logic."""

from __future__ import annotations

import json
import os
import platform
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

CONFIG_PATH = BASE_DIR / "config" / "channels.json"
LOCAL_DB_PATH = BASE_DIR / "data" / "local_db.json"
TEMP_DIR = BASE_DIR / "temp"
OUTPUT_DIR = BASE_DIR / "output"
SFX_DIR = BASE_DIR / "sfx"
FONTS_DIR = BASE_DIR / "fonts"

# Brand visual theme: Dark Obsidian & Antique Gold
THEME_OBSIDIAN_HEX = "#0B0C10"
THEME_GOLD_HEX = "#D4AF37"
THEME_TEXT_HEX = "#F5F2EB"
THEME_OBSIDIAN_RGB = (11, 12, 16)
THEME_GOLD_RGB = (212, 175, 55)
THEME_TEXT_RGB = (245, 242, 235)


@dataclass(frozen=True)
class FormatSpec:
    name: str
    width: int
    height: int
    fps: int
    min_duration: int
    max_duration: int
    target_duration: int
    min_words: int
    max_words: int
    min_scenes: int
    max_scenes: int
    ffmpeg_preset: str


FORMAT_SPECS: Dict[str, FormatSpec] = {
    "short": FormatSpec(
        name="short",
        width=1080,
        height=1920,
        fps=30,
        min_duration=28,
        max_duration=42,
        target_duration=35,
        min_words=85,
        max_words=105,
        min_scenes=10,
        max_scenes=12,
        ffmpeg_preset="veryfast",
    ),
    "medium": FormatSpec(
        name="medium",
        width=1920,
        height=1080,
        fps=30,
        min_duration=480,
        max_duration=720,
        target_duration=600,
        min_words=1350,
        max_words=1750,
        min_scenes=28,
        max_scenes=36,
        ffmpeg_preset="veryfast",
    ),
    "deep_dive": FormatSpec(
        name="deep_dive",
        width=1920,
        height=1080,
        fps=30,
        min_duration=1800,
        max_duration=2400,
        target_duration=2040,
        min_words=4600,
        max_words=5800,
        min_scenes=55,
        max_scenes=75,
        ffmpeg_preset="superfast",
    ),
}


def load_channels_config() -> Dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def get_channels(region: str = "all") -> List[Dict[str, Any]]:
    cfg = load_channels_config()
    channels = cfg["channels"]
    if region == "all":
        return channels
    return [c for c in channels if c["region"] == region]


def get_stagger_minutes() -> int:
    cfg = load_channels_config()
    return int(cfg.get("brand", {}).get("stagger_minutes", 5))


def get_target_platform() -> str:
    val = os.getenv("TARGET_PLATFORM", "all").strip().lower()
    return val if val in {"all", "youtube", "facebook"} else "all"


def _fc_match(pattern: str) -> Optional[str]:
    try:
        res = subprocess.run(
            ["fc-match", "-f", "%{file}", pattern],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        out = res.stdout.strip()
        if res.returncode == 0 and out and Path(out).exists():
            return out
    except Exception:
        pass
    return None


def resolve_font_for_language(language: str, weight: str = "bold") -> str:
    """Resolve a crisp font path on both Linux (ubuntu-latest) and Windows."""
    lang = (language or "en").lower()
    is_cjk = lang in {"ja", "ko"}

    # 1. Bundled fonts/ override if user drops custom TTF/OTF files
    if FONTS_DIR.exists():
        preferred = (
            ["NotoSansCJK", "NotoSansJP", "NotoSansKR"]
            if is_cjk
            else ["Montserrat-Black", "Montserrat-Bold", "Montserrat"]
        )
        for p in sorted(FONTS_DIR.glob("*")):
            if p.suffix.lower() in {".ttf", ".otf", ".ttc"} and any(
                tag.lower() in p.name.lower() for tag in preferred
            ):
                return str(p)

    system = platform.system().lower()

    if system != "windows":
        if lang == "ja":
            candidates = [
                _fc_match("Noto Sans CJK JP:style=Bold"),
                _fc_match("Noto Sans JP:style=Bold"),
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
                "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
            ]
        elif lang == "ko":
            candidates = [
                _fc_match("Noto Sans CJK KR:style=Bold"),
                _fc_match("Noto Sans KR:style=Bold"),
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
                "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
            ]
        else:
            style = "Black" if weight == "black" else "Bold"
            candidates = [
                _fc_match(f"Montserrat:style={style}"),
                _fc_match("Montserrat:style=Bold"),
                "/usr/share/fonts/truetype/montserrat/Montserrat-Black.ttf",
                "/usr/share/fonts/truetype/montserrat/Montserrat-Bold.ttf",
                _fc_match("DejaVu Sans:style=Bold"),
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            ]
        for path in candidates:
            if path and Path(path).exists():
                return path
        return "Sans"

    # Windows fallback paths
    win_fonts = Path("C:/Windows/Fonts")
    if lang == "ja":
        win_candidates = ["meiryob.ttc", "meiryo.ttc", "YuGothB.ttc", "msgothic.ttc"]
    elif lang == "ko":
        win_candidates = ["malgunbd.ttf", "malgun.ttf", "gulim.ttc"]
    else:
        win_candidates = [
            "Montserrat-Black.ttf",
            "Montserrat-Bold.ttf",
            "segoeuib.ttf",
            "arialbd.ttf",
            "arial.ttf",
        ]
    for name in win_candidates:
        candidate = win_fonts / name
        if candidate.exists():
            return str(candidate)
    return "Arial"


def compute_publish_time_utc(
    slot_name: str,
    batch_index: int,
    now_utc: Optional[datetime] = None,
) -> datetime:
    """
    Compute the exact staggered UTC publish timestamp (+5 minutes per language).

    Slots (with >=5h37m buffer from cron start):
      - asia_shorts: run 00:23 UTC -> publish 06:00 UTC (+ batch_index * 5m)
      - west_shorts: run 08:23 UTC -> publish 14:00 UTC (+ batch_index * 5m)
      - night_mega:  run 19:23 UTC -> publish 01:00 UTC next day (+ batch_index * 5m)
    """
    now = now_utc or datetime.now(timezone.utc)
    stagger = get_stagger_minutes() * max(0, batch_index)

    if slot_name == "asia_shorts":
        base = now.replace(hour=6, minute=0, second=0, microsecond=0)
        if base <= now + timedelta(minutes=20):
            base += timedelta(days=1)
    elif slot_name == "west_shorts":
        base = now.replace(hour=14, minute=0, second=0, microsecond=0)
        if base <= now + timedelta(minutes=20):
            base += timedelta(days=1)
    elif slot_name == "night_mega":
        base = (now + timedelta(days=1)).replace(hour=1, minute=0, second=0, microsecond=0)
        if now.hour < 1:
            base = now.replace(hour=1, minute=0, second=0, microsecond=0)
    else:
        # Manual / ad-hoc run: schedule 30m from now + stagger
        base = now + timedelta(minutes=30)

    return base + timedelta(minutes=stagger)


def resolve_slot_and_mode(
    mode_arg: str = "auto",
    region_arg: str = "auto",
    now_utc: Optional[datetime] = None,
) -> tuple[str, str, str]:
    """
    Resolve (slot_name, mode, region) for cron or manual dispatch.
    Cron schedule (UTC):
      - 00:23 UTC: asia_shorts -> short, asia
      - 08:23 UTC: west_shorts -> short, west
      - 19:23 UTC: night_mega  -> Mon/Wed=medium, Fri=deep_dive, other=short, all
    """
    now = now_utc or datetime.now(timezone.utc)
    hour = now.hour

    if hour < 5:
        default_slot, default_region, default_mode = "asia_shorts", "asia", "short"
    elif hour < 15:
        default_slot, default_region, default_mode = "west_shorts", "west", "short"
    else:
        default_slot, default_region = "night_mega", "all"
        weekday = now.weekday()  # Mon=0, Tue=1, Wed=2, Thu=3, Fri=4, Sat=5, Sun=6
        if weekday in (0, 2):
            default_mode = "medium"
        elif weekday == 4:
            default_mode = "deep_dive"
        else:
            default_mode = "short"

    mode = default_mode if mode_arg == "auto" else mode_arg
    region = default_region if region_arg == "auto" else region_arg
    slot = default_slot if (mode_arg == "auto" and region_arg == "auto") else "manual"
    return slot, mode, region
