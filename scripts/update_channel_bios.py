"""Update all 7 YouTube channel and 7 Facebook page bios with localized 5-part series descriptions."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import get_channels
from engine.publisher import Publisher


def main() -> None:
    parser = argparse.ArgumentParser(description="Update Relic Archive bios across all 14 platforms")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview bio changes without applying (default)")
    mode.add_argument("--execute", action="store_true", help="Apply updated bios via API")
    args = parser.parse_args()

    pub = Publisher()
    for ch in get_channels("all"):
        lang = ch["language"].upper()
        print(f"\n[{lang}] {ch['brand_name']} (Country: {ch['target_country']})")
        print(f"  Bio: {ch['channel_description']}")
        if args.execute:
            try:
                yt_res = pub.configure_youtube_channel_metadata(ch)
                print(f"  YouTube: {yt_res}")
            except Exception as exc:
                print(f"  YouTube error: {exc}")
            try:
                fb_res = pub.configure_facebook_page_bio(ch)
                print(f"  Facebook: {fb_res}")
            except Exception as exc:
                print(f"  Facebook error: {exc}")


if __name__ == "__main__":
    main()
