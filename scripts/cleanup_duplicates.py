"""Scan all 7 YouTube channels and 7 Facebook pages for duplicates and safely clean extras."""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import get_channels
from engine.history import compute_description_signature, normalize_text
from engine.publisher import GRAPH_URL, Publisher


def _parse_iso_duration(iso_dur: str) -> int:
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso_dur or "")
    if not m:
        return 0
    h, mins, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mins * 60 + s


def _parse_ts(ts_str: str) -> float:
    if not ts_str:
        return 0.0
    try:
        return datetime.fromisoformat(ts_str.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _find_duplicates(items: List[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], List[Dict[str, Any]], str]]:
    """
    Group duplicates by normalized title, identical description signature,
    or identical duration uploaded within a 6-hour window.
    Keep highest-view (tie-break: oldest) copy and return extra copies to delete.
    """
    n = len(items)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    reasons: Dict[int, str] = {}
    for i in range(n):
        for j in range(i + 1, n):
            a, b = items[i], items[j]
            if a["norm_title"] and a["norm_title"] == b["norm_title"]:
                union(i, j)
                reasons[find(i)] = "identical normalized title"
            elif (
                a["desc_sig"]
                and b["desc_sig"]
                and len(a.get("description", "")) > 25
                and a["desc_sig"] == b["desc_sig"]
            ):
                union(i, j)
                reasons[find(i)] = "identical description"
            elif (
                a["duration"] > 5
                and abs(a["duration"] - b["duration"]) <= 1
                and abs(a["ts"] - b["ts"]) <= 21600
            ):
                union(i, j)
                reasons[find(i)] = "identical duration within 6h window"

    groups: Dict[int, List[Dict[str, Any]]] = {}
    for idx, item in enumerate(items):
        groups.setdefault(find(idx), []).append(item)

    results: List[Tuple[Dict[str, Any], List[Dict[str, Any]], str]] = []
    for root, grp in groups.items():
        if len(grp) <= 1:
            continue
        # Keep highest views, tie-break by oldest timestamp
        grp_sorted = sorted(grp, key=lambda x: (-x["views"], x["ts"]))
        keeper = grp_sorted[0]
        dups = grp_sorted[1:]
        results.append((keeper, dups, reasons.get(root, "duplicate match")))
    return results


def scan_youtube_channel(pub: Publisher, ch: Dict[str, Any]) -> List[Dict[str, Any]]:
    rt = os.getenv(ch["youtube_token_env"], "").strip()
    if not (rt and pub.yt_client_id and pub.yt_client_secret):
        return []
    yt = pub._build_youtube_service(rt)
    mine = yt.channels().list(part="contentDetails", mine=True).execute()
    c_items = mine.get("items") or []
    if not c_items:
        return []
    uploads_id = c_items[0]["contentDetails"]["relatedPlaylists"]["uploads"]

    vid_ids: List[str] = []
    page_token = None
    while True:
        pl = (
            yt.playlistItems()
            .list(
                part="contentDetails",
                playlistId=uploads_id,
                maxResults=50,
                pageToken=page_token,
            )
            .execute()
        )
        vid_ids.extend(
            it["contentDetails"]["videoId"]
            for it in pl.get("items", [])
            if it.get("contentDetails", {}).get("videoId")
        )
        page_token = pl.get("nextPageToken")
        if not page_token:
            break

    items: List[Dict[str, Any]] = []
    for i in range(0, len(vid_ids), 50):
        batch = vid_ids[i : i + 50]
        vresp = (
            yt.videos()
            .list(part="snippet,contentDetails,statistics,status", id=",".join(batch))
            .execute()
        )
        for v in vresp.get("items", []):
            snip = v.get("snippet", {})
            title = snip.get("title", "")
            desc = snip.get("description", "")
            vid = v["id"]
            items.append(
                {
                    "id": vid,
                    "title": title,
                    "norm_title": normalize_text(re.sub(r"#shorts\b", "", title, flags=re.I)),
                    "description": desc,
                    "desc_sig": compute_description_signature(desc),
                    "duration": _parse_iso_duration(v.get("contentDetails", {}).get("duration", "")),
                    "views": int(v.get("statistics", {}).get("viewCount", 0)),
                    "ts": _parse_ts(snip.get("publishedAt", "")),
                    "status": v.get("status", {}).get("privacyStatus", ""),
                    "url": f"https://www.youtube.com/watch?v={vid}",
                }
            )
    return items


def scan_facebook_page(ch: Dict[str, Any]) -> List[Dict[str, Any]]:
    page_id = os.getenv(ch["fb_page_id_env"], "").strip()
    token = os.getenv(ch["fb_token_env"], "").strip()
    if not (page_id and token):
        return []

    seen: Dict[str, Dict[str, Any]] = {}
    for edge in ("videos", "video_reels"):
        url = f"{GRAPH_URL}/{page_id}/{edge}"
        params = {
            "fields": "id,title,description,length,created_time,permalink_url,views",
            "limit": 50,
            "access_token": token,
        }
        try:
            resp = requests.get(url, params=params, timeout=30)
            if not resp.ok:
                continue
            for v in resp.json().get("data", []):
                vid = str(v.get("id", ""))
                if not vid or vid in seen:
                    continue
                desc = v.get("description", "") or ""
                title = (v.get("title") or desc.splitlines()[0] if desc else "") or vid
                permalink = v.get("permalink_url") or f"https://www.facebook.com/{page_id}/videos/{vid}"
                if permalink.startswith("/"):
                    permalink = f"https://www.facebook.com{permalink}"
                seen[vid] = {
                    "id": vid,
                    "title": title[:90],
                    "norm_title": normalize_text(title),
                    "description": desc,
                    "desc_sig": compute_description_signature(desc),
                    "duration": int(round(float(v.get("length", 0) or 0))),
                    "views": int(v.get("views", 0) or 0),
                    "ts": _parse_ts(v.get("created_time", "")),
                    "url": permalink,
                }
        except Exception:
            continue
    return list(seen.values())


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan & clean duplicate videos across 14 Relic Archive platforms")
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument("--dry-run", action="store_true", help="Preview duplicates without deleting (default)")
    mode_grp.add_argument("--execute", action="store_true", help="Delete detected duplicate copies")
    args = parser.parse_args()
    execute = bool(args.execute)

    pub = Publisher()
    channels = get_channels("all")
    total_dups_found = 0
    total_deleted = 0
    manual_fb_urls: List[str] = []

    print(f"=== Relic Archive Duplicate Scan ({'EXECUTE' if execute else 'DRY-RUN'}) ===\n")

    for ch in channels:
        lang = ch["language"].upper()
        # 1. YouTube scan
        try:
            yt_items = scan_youtube_channel(pub, ch)
            yt_dups = _find_duplicates(yt_items)
            print(f"[YT {lang}] {ch['brand_name']}: {len(yt_items)} videos scanned | {sum(len(d[1]) for d in yt_dups)} duplicates")
            for keeper, dups, reason in yt_dups:
                print(f"  KEEP: {keeper['id']} ({keeper['views']} views) — {keeper['title'][:60]} [{reason}]")
                for dup in dups:
                    total_dups_found += 1
                    print(f"    DUP: {dup['id']} ({dup['views']} views) -> {dup['url']}")
                    if execute:
                        yt = pub._build_youtube_service(os.getenv(ch["youtube_token_env"], ""))
                        yt.videos().delete(id=dup["id"]).execute()
                        total_deleted += 1
                        print(f"      DELETED YT {dup['id']}")
        except Exception as exc:
            print(f"[YT {lang}] Scan error: {exc}")

        # 2. Facebook scan
        try:
            fb_items = scan_facebook_page(ch)
            fb_dups = _find_duplicates(fb_items)
            print(f"[FB {lang}] {ch['brand_name']}: {len(fb_items)} videos scanned | {sum(len(d[1]) for d in fb_dups)} duplicates")
            token = os.getenv(ch["fb_token_env"], "").strip()
            for keeper, dups, reason in fb_dups:
                print(f"  KEEP: {keeper['id']} ({keeper['views']} views) — {keeper['title'][:60]} [{reason}]")
                for dup in dups:
                    total_dups_found += 1
                    print(f"    DUP: {dup['id']} ({dup['views']} views) -> {dup['url']}")
                    if execute:
                        r = requests.delete(
                            f"{GRAPH_URL}/{dup['id']}",
                            params={"access_token": token},
                            timeout=20,
                        )
                        if r.ok and r.json().get("success", True):
                            total_deleted += 1
                            print(f"      DELETED FB {dup['id']}")
                        else:
                            print(f"      MANUAL DELETE NEEDED ({r.status_code}): {dup['url']}")
                            manual_fb_urls.append(dup["url"])
        except Exception as exc:
            print(f"[FB {lang}] Scan error: {exc}")

    print(f"\n=== Summary: {total_dups_found} extra duplicate(s) found | {total_deleted} deleted ===")
    if manual_fb_urls:
        print("\nFacebook URLs requiring manual deletion (API permission limit):")
        for u in manual_fb_urls:
            print(f"  - {u}")


if __name__ == "__main__":
    main()
