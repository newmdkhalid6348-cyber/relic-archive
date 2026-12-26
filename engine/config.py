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
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

CONFIG_PATH = BASE_DIR / "config" / "channels.json"
LOCAL_DB_PATH = BASE_DIR / "data" / "local_db.json"
RECENT_THUMBNAILS_PATH = BASE_DIR / "data" / "recent_thumbnails.json"
TEMP_DIR = BASE_DIR / "temp"
OUTPUT_DIR = BASE_DIR / "output"
SFX_DIR = BASE_DIR / "sfx"
FONTS_DIR = BASE_DIR / "fonts"

# Safely disable YouTube auto-commenting while keeping Facebook comments untouched
ENABLE_YOUTUBE_AUTO_COMMENT = False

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
        fps=60,
        min_duration=40,
        max_duration=80,
        target_duration=56,
        min_words=100,
        max_words=135,
        min_scenes=12,
        max_scenes=14,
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


def get_channels(region: str = "all", language: Optional[str] = None) -> List[Dict[str, Any]]:
    cfg = load_channels_config()
    channels = cfg["channels"]
    if language and language.lower() != "all":
        langs = {x.strip().lower() for x in language.split(",") if x.strip()}
        return [c for c in channels if c["language"] in langs]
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


BDT_TZ = timezone(timedelta(hours=6))


def resolve_alternating_long_format(target_publish_utc: datetime) -> str:
    """
    Strictly alternate Long Video format every calendar day (never two same days in a row,
    even across month/year boundaries) using BDT date ordinal parity:
      - Even ordinal day -> medium (8-12 min)
      - Odd ordinal day  -> deep_dive (30-40 min)
    """
    bdt_dt = target_publish_utc.astimezone(BDT_TZ)
    if bdt_dt.date().toordinal() % 2 == 0:
        return "medium"
    return "deep_dive"


def compute_prime_publish_time_utc(
    channel: Dict[str, Any],
    slot_type: str,
    now_utc: Optional[datetime] = None,
) -> datetime:
    """
    Compute the exact DST-aware UTC publish timestamp for (channel, slot_type)
    from `iana_timezone` + `prime_schedule_local` (falling back to `prime_schedule_bdt`).
    If target local time is already within 35 min or past, rolls safely to tomorrow's slot.
    """
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    tz_name = channel.get("iana_timezone")
    local_hhmm = (channel.get("prime_schedule_local") or {}).get(slot_type)
    if tz_name and local_hhmm:
        local_tz = ZoneInfo(str(tz_name))
        now_local = now.astimezone(local_tz)
        hh, mm = (int(p) for p in str(local_hhmm).split(":"))
        target_local = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target_local <= now_local + timedelta(minutes=35):
            target_local += timedelta(days=1)
        return target_local.astimezone(timezone.utc)

    now_bdt = now.astimezone(BDT_TZ)
    bdt_hhmm = (channel.get("prime_schedule_bdt") or {}).get(slot_type)
    if not bdt_hhmm:
        return now + timedelta(minutes=30)

    hh, mm = (int(p) for p in bdt_hhmm.split(":"))
    target_bdt = now_bdt.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target_bdt <= now_bdt + timedelta(minutes=35):
        target_bdt += timedelta(days=1)
    return target_bdt.astimezone(timezone.utc)


def compute_publish_time_utc(
    slot_name: str,
    batch_index: int,
    now_utc: Optional[datetime] = None,
    channel: Optional[Dict[str, Any]] = None,
) -> datetime:
    """
    Compute the exact UTC publish timestamp.
    Uses country prime-time BDT schedule when `slot_name` is one of
    `short_1`, `short_2`, `long`, `short_3` and `channel` is provided.
    """
    if channel and slot_name in {"short_1", "short_2", "long", "short_3"}:
        return compute_prime_publish_time_utc(channel, slot_name, now_utc=now_utc)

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
        base = now + timedelta(minutes=30)

    return base + timedelta(minutes=stagger)


def resolve_slot_and_mode(
    mode_arg: str = "auto",
    region_arg: str = "auto",
    now_utc: Optional[datetime] = None,
    slot_arg: str = "auto",
    channel: Optional[Dict[str, Any]] = None,
) -> tuple[str, str, str]:
    """
    Resolve (slot_name, mode, region) for cron or manual dispatch.
    When `slot_arg` is `short_1`/`short_2`/`short_3`, resolves `short`.
    When `slot_arg` is `long`, uses `resolve_alternating_long_format` on the BDT target publish day.
    """
    now = now_utc or datetime.now(timezone.utc)
    if slot_arg in {"short_1", "short_2", "short_3"}:
        mode = "short" if mode_arg == "auto" else mode_arg
        return slot_arg, mode, region_arg

    if slot_arg == "long":
        if mode_arg == "auto":
            target_pub = (
                compute_prime_publish_time_utc(channel, "long", now)
                if channel
                else (now + timedelta(hours=6))
            )
            mode = resolve_alternating_long_format(target_pub)
        else:
            mode = mode_arg
        return "long", mode, region_arg

    hour = now.hour
    if hour < 5:
        default_slot, default_region, default_mode = "asia_shorts", "asia", "short"
    elif hour < 15:
        default_slot, default_region, default_mode = "west_shorts", "west", "short"
    else:
        default_slot, default_region = "night_mega", "all"
        weekday = now.weekday()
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
