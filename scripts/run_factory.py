"""CLI entrypoint for GitHub Actions and local execution."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.pipeline import run_pipeline


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Relic Archive Video Factory")
    parser.add_argument("--mode", default="auto", choices=["auto", "short", "medium", "deep_dive"])
    parser.add_argument("--region", default="auto", choices=["auto", "all", "west", "asia"])
    parser.add_argument(
        "--slot",
        default="auto",
        choices=["auto", "short_1", "short_2", "long", "short_3"],
    )
    parser.add_argument("--language", default="all")
    parser.add_argument("--topic", default=None)
    parser.add_argument("--platform", default="all", choices=["all", "youtube", "facebook"])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    result = run_pipeline(
        mode=args.mode,
        region=args.region,
        topic=args.topic,
        platform=args.platform,
        dry_run=args.dry_run,
        slot=args.slot,
        language=args.language,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
