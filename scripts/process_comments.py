"""Standalone queue processor for delayed smart first comments."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.comments_queue import process_pending_comments


def main() -> None:
    try:
        stats = process_pending_comments()
        print(json.dumps({"status": "ok", **stats}, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"status": "error", "detail": str(exc)[:200]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
