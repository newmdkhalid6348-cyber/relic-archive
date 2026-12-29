"""Full-archive dual-source topic & performance audit for Relic Archive (7 YT Channels + 7 FB Pages).

- Fetches full archive across all 7 YouTube channels and 7 Facebook Pages (no skipping).
- Uses existing `Publisher.fetch_facebook_video_insights` (`read_insights`) for FB retention/views.
- Merges new snapshots into `data/metrics_history_cache.json` (never discards historical records).
- Filters out videos younger than 48 hours from scoring.
- Scores and ranks `pages` (Facebook) and `channels` (YouTube) independently using:
    70% cumulative all-time views & retention/engagement + 30% recent 7-14 day momentum.
- Writes zero-cost rule-based `config/topic_weights.json` (75% top performers / 25% exploration)
  and compact non-secret summary `reports/topic_audit_summary.md`.
- NEVER logs or writes any API key, token, or credential value.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from engine.config import get_channels  # noqa: E402
from engine.publisher import GRAPH_URL, Publisher  # noqa: E402

load_dotenv(BASE_DIR / ".env")

CACHE_PATH = BASE_DIR / "data" / "metrics_history_cache.json"
WEIGHTS_PATH = BASE_DIR / "config" / "topic_weights.json"
REPORT_PATH = BASE_DIR / "reports" / "topic_audit_summary.md"

MIN_AGE_HOURS = 48.0
MOMENTUM_WINDOW_DAYS = 14
TOP_SHARE = 0.75
EXPLORE_SHARE = 0.25

# Relic Archive niche-only topic buckets (multilingual keyword matching, zero LLM cost)
TOPIC_BUCKETS: Dict[str, List[str]] = {
    "ancient_metallurgy_nano": [
        "alloy", "chrome", "zinc", "bronze", "gold", "iron", "nano", "plating", "sword", "smelt",
        "metallurg", "metal", "copper", "aleación", "bronce", "oro", "zinc", "cromo", "hierro",
        "legierung", "bronze", "gold", "nano", "metall", "alliage", "or", "fer", "liga", "ouro",
        "cobre", "合金", "青銅", "金属", "メッキ", "ナノ", "鋼", "鋳造", "합금", "청동", "금속", "도금", "나노",
    ],
    "acoustic_resonance_temples": [
        "acoustic", "sound", "resonance", "singing", "roar", "echo", "music", "frequency",
        "acústic", "sonido", "resonancia", "rugido", "akustik", "klang", "resonanz", "acoustique",
        "sonore", "acústica", "som", "音響", "歌う", "咆哮", "音", "共鳴", "음향", "소리", "공명",
    ],
    "precision_megaliths_stone": [
        "megalith", "monolith", "stone", "granite", "pillar", "lathe", "crystal", "carved",
        "ton", "spheres", "dagger", "megalit", "piedra", "esfera", "stein", "säule", "granit",
        "mégalith", "pierre", "monolithe", "pedra", "esfera", "巨石", "柱", "旋盤", "結晶", "石",
        "거석", "기둥", "석재", "정밀", "수정", "돌",
    ],
    "underground_labyrinths": [
        "labyrinth", "underground", "tunnel", "cavern", "cave", "chamber", "vault", "hawara",
        "derinkuyu", "chavín", "chavin", "laberinto", "subterrán", "cueva", "túnel", "labyrinth",
        "unterirdisch", "höhle", "labyrinthe", "souterrain", "grotte", "labirinto", "subterrân",
        "迷宮", "地下", "洞窟", "トンネル", "미궁", "지하", "동굴", "터널",
    ],
    "vitrified_heat_anomalies": [
        "vitrif", "glass", "melted", "heat", "silica", "fused", "verglas", "vidro", "vidrio",
        "hitze", "glaz", "ガラス", "溶解", "熱線", "ガラス化", "유리", "고열", "용융",
    ],
    "hydraulic_optical_engineering": [
        "hydraulic", "water", "pipe", "aqueduct", "lens", "optic", "mirror", "pump", "seismic",
        "babylon", "hidráulic", "agua", "sism", "wasser", "hydraulique", "optique", "sismique",
        "água", "hidráulica", "揚水", "パイプ", "水流", "光学", "レンズ", "수압", "배관", "광학", "렌즈",
    ],
    "sunken_submerged_ruins": [
        "sunken", "submerged", "underwater", "ocean", "sea", "sumergid", "océano", "versunken",
        "meer", "englouti", "océan", "submers", "海底", "沈む", "水中", "해저", "바다", "침몰",
    ],
    "ancient_astronomy_ciphers": [
        "star", "map", "calendar", "cipher", "script", "tablet", "astron", "solar", "magnetic",
        "compass", "antikythera", "mapa", "estelar", "tablilla", "stern", "karte", "carte",
        "étoile", "astrolabe", "天体", "印章", "暗号", "地図", "星", "암호", "점토판", "천체", "지도", "별",
    ],
}


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def _parse_yt_duration(iso_dur: str) -> int:
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso_dur or "")
    if not m:
        return 0
    h, mn, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mn * 60 + s


def _classify_topic(title: str) -> str:
    low = (title or "").lower()
    best_bucket = "general_ancient_relic"
    best_hits = 0
    for bucket, kws in TOPIC_BUCKETS.items():
        hits = sum(1 for kw in kws if kw in low)
        if hits > best_hits:
            best_hits = hits
            best_bucket = bucket
    return best_bucket


def _load_cache() -> Dict[str, Any]:
    if CACHE_PATH.exists():
        try:
            data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "records" in data:
                return data
        except Exception:
            pass
    return {"version": 1, "updated_at_utc": None, "records": {}}


def _save_cache(cache: Dict[str, Any]) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    cache["updated_at_utc"] = _now_utc().isoformat()
    tmp = CACHE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE_PATH)


def _merge_record(
    cache_records: Dict[str, Any],
    key: str,
    payload: Dict[str, Any],
    now_iso: str,
) -> Dict[str, Any]:
    existing = cache_records.get(key, {})
    snapshots: List[Dict[str, Any]] = list(existing.get("snapshots") or [])
    snapshots.append(
        {
            "ts": now_iso,
            "views": int(payload.get("views") or 0),
            "likes": int(payload.get("likes") or 0),
            "comments": int(payload.get("comments") or 0),
            "avg_watch_sec": round(float(payload.get("avg_watch_sec") or 0.0), 2),
        }
    )
    # Keep up to 16 historical snapshots per video so 7-14 day deltas stay accurate
    snapshots = snapshots[-16:]

    merged = {
        **existing,
        **payload,
        "first_seen_at": existing.get("first_seen_at") or now_iso,
        "last_fetched_at": now_iso,
        "snapshots": snapshots,
    }
    cache_records[key] = merged
    return merged


def _fetch_youtube_full_archive(
    channels: List[Dict[str, Any]],
    cache_records: Dict[str, Any],
    now_iso: str,
) -> Tuple[int, List[str]]:
    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return 0, ["Missing YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET"]

    fetched = 0
    errors: List[str] = []
    for ch in channels:
        lang = ch["language"]
        tok = os.getenv(ch["youtube_token_env"], "").strip()
        if not tok:
            errors.append(f"YT {lang.upper()}: missing refresh token env")
            continue
        try:
            creds = Credentials(
                token=None,
                refresh_token=tok,
                token_uri="https://oauth2.googleapis.com/token",
                client_id=client_id,
                client_secret=client_secret,
            )
            creds.refresh(Request())
            yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
            ch_items = (
                yt.channels()
                .list(part="contentDetails,statistics", mine=True)
                .execute()
                .get("items", [])
            )
            if not ch_items:
                errors.append(f"YT {lang.upper()}: channel not found")
                continue
            uploads_pl = ch_items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
            vids: List[str] = []
            page_tok: Optional[str] = None
            while True:
                pl_r = (
                    yt.playlistItems()
                    .list(
                        part="contentDetails",
                        playlistId=uploads_pl,
                        maxResults=50,
                        pageToken=page_tok,
                    )
                    .execute()
                )
                for item in pl_r.get("items", []):
                    vid = item.get("contentDetails", {}).get("videoId")
                    if vid:
                        vids.append(vid)
                page_tok = pl_r.get("nextPageToken")
                if not page_tok:
                    break

            for i in range(0, len(vids), 50):
                batch = vids[i : i + 50]
                v_r = (
                    yt.videos()
                    .list(part="snippet,statistics,contentDetails,status", id=",".join(batch))
                    .execute()
                    .get("items", [])
                )
                for v in v_r:
                    if v.get("status", {}).get("privacyStatus") != "public":
                        continue
                    sn = v.get("snippet", {})
                    st = v.get("statistics", {})
                    dur = _parse_yt_duration(v.get("contentDetails", {}).get("duration", ""))
                    title = str(sn.get("title") or "")
                    payload = {
                        "source": "youtube",
                        "language": lang,
                        "video_id": v["id"],
                        "title": title[:140],
                        "topic_bucket": _classify_topic(title),
                        "format": "short" if dur <= 90 else "long",
                        "duration_sec": dur,
                        "published_at": sn.get("publishedAt"),
                        "views": int(st.get("viewCount") or 0),
                        "likes": int(st.get("likeCount") or 0),
                        "comments": int(st.get("commentCount") or 0),
                        "impressions": 0,
                        "avg_watch_sec": 0.0,
                    }
                    _merge_record(cache_records, f"yt:{lang}:{v['id']}", payload, now_iso)
                    fetched += 1
        except Exception as exc:
            errors.append(f"YT {lang.upper()}: {type(exc).__name__}")
    return fetched, errors


def _fetch_facebook_full_archive(
    channels: List[Dict[str, Any]],
    cache_records: Dict[str, Any],
    now_iso: str,
) -> Tuple[int, List[str]]:
    pub = Publisher()
    fetched = 0
    errors: List[str] = []
    for ch in channels:
        lang = ch["language"]
        pid = os.getenv(ch["fb_page_id_env"], "").strip()
        tok = os.getenv(ch["fb_token_env"], "").strip()
        if not pid or not tok:
            errors.append(f"FB {lang.upper()}: missing page id or token env")
            continue
        try:
            next_url: Optional[str] = f"{GRAPH_URL}/{pid}/videos"
            params: Optional[Dict[str, Any]] = {
                "fields": "id,title,description,length,views,published,created_time,likes.summary(true),comments.summary(true)",
                "limit": 50,
                "access_token": tok,
            }
            raw_videos: List[Dict[str, Any]] = []
            while next_url:
                resp = requests.get(next_url, params=params, timeout=25)
                params = None
                if not resp.ok:
                    errors.append(f"FB {lang.upper()}: HTTP {resp.status_code}")
                    break
                body = resp.json() or {}
                for v in body.get("data", []):
                    if v.get("published") is not False and v.get("id"):
                        raw_videos.append(v)
                next_url = (body.get("paging") or {}).get("next")

            def _fetch_one_insight(v_item: Dict[str, Any]) -> Tuple[Dict[str, Any], int, int, float, Optional[str]]:
                vid = str(v_item.get("id") or "")
                views = int(v_item.get("views") or 0)
                cache_key = f"fb:{lang}:{vid}"
                prev = cache_records.get(cache_key, {})
                prev_ts = _parse_iso(prev.get("insights_fetched_at"))
                need_insights = (prev_ts is None) or (
                    (_now_utc() - prev_ts) >= timedelta(hours=24)
                )
                if not need_insights:
                    return (
                        v_item,
                        views,
                        int(prev.get("impressions") or 0),
                        float(prev.get("avg_watch_sec") or 0.0),
                        prev.get("insights_fetched_at"),
                    )
                ins = pub.fetch_facebook_video_insights(ch, vid)
                if ins.get("status") == "ok":
                    m = ins.get("metrics") or {}
                    views = max(views, int(m.get("total_video_views") or 0))
                    impressions = int(m.get("total_video_impressions") or 0)
                    avg_ms = float(m.get("total_video_avg_time_watched") or 0.0)
                    avg_watch_sec = round(avg_ms / 1000.0, 2) if avg_ms > 1000 else round(avg_ms, 2)
                    return v_item, views, impressions, avg_watch_sec, now_iso
                return v_item, views, 0, 0.0, prev.get("insights_fetched_at")

            with ThreadPoolExecutor(max_workers=8) as pool:
                for v, views, impressions, avg_watch_sec, insights_ts in pool.map(_fetch_one_insight, raw_videos):
                    vid = str(v.get("id") or "")
                    title = str(v.get("title") or "").strip()
                    if not title:
                        desc = str(v.get("description") or "").strip()
                        title = desc.splitlines()[0] if desc else ""
                    dur = int(round(float(v.get("length") or 0.0)))
                    payload = {
                        "source": "facebook",
                        "language": lang,
                        "video_id": vid,
                        "title": title[:140],
                        "topic_bucket": _classify_topic(title),
                        "format": "short" if dur <= 90 else "long",
                        "duration_sec": dur,
                        "published_at": v.get("created_time"),
                        "views": views,
                        "likes": int((v.get("likes") or {}).get("summary", {}).get("total_count", 0)),
                        "comments": int((v.get("comments") or {}).get("summary", {}).get("total_count", 0)),
                        "impressions": impressions,
                        "avg_watch_sec": avg_watch_sec,
                        "insights_fetched_at": insights_ts,
                    }
                    _merge_record(cache_records, f"fb:{lang}:{vid}", payload, now_iso)
                    fetched += 1
            print(f"FB {lang.upper()}: merged {len(raw_videos)} videos", flush=True)
        except Exception as exc:
            errors.append(f"FB {lang.upper()}: {type(exc).__name__}")
    return fetched, errors


def _score_record(rec: Dict[str, Any], now: datetime) -> Tuple[float, float, float]:
    """
    Return (blended_score, all_time_score, momentum_score).
    Blend: 70% cumulative all-time views & retention/engagement + 30% recent 7-14 day momentum.
    """
    views = float(rec.get("views") or 0.0)
    likes = float(rec.get("likes") or 0.0)
    comments = float(rec.get("comments") or 0.0)
    avg_watch = float(rec.get("avg_watch_sec") or 0.0)
    dur = max(1.0, float(rec.get("duration_sec") or 1.0))

    eng_bonus = (likes * 8.0) + (comments * 16.0)
    retention_ratio = min(1.0, avg_watch / dur) if avg_watch > 0 else 0.0
    all_time_score = views + eng_bonus + (views * retention_ratio * 0.5)

    # Momentum over recent 7-14 day window: delta vs oldest snapshot inside window (or published age proxy)
    snaps = rec.get("snapshots") or []
    cutoff_14d = now - timedelta(days=MOMENTUM_WINDOW_DAYS)
    pub_dt = _parse_iso(rec.get("published_at"))
    window_snaps = [s for s in snaps if (_parse_iso(s.get("ts")) or now) >= cutoff_14d]
    if len(window_snaps) >= 2:
        delta_views = max(0.0, float(window_snaps[-1].get("views") or 0) - float(window_snaps[0].get("views") or 0))
        momentum_score = delta_views + (likes * 3.0) + (comments * 6.0)
    elif pub_dt and pub_dt >= cutoff_14d:
        age_days = max(2.0, (now - pub_dt).total_seconds() / 86400.0)
        momentum_score = (views / age_days) * 7.0 + (likes * 3.0) + (comments * 6.0)
    else:
        momentum_score = views * 0.12

    blended = (0.70 * all_time_score) + (0.30 * momentum_score)
    return round(blended, 2), round(all_time_score, 2), round(momentum_score, 2)


def _rank_source(
    cache_records: Dict[str, Any],
    source_name: str,
    now: datetime,
) -> Dict[str, Any]:
    cutoff_mature = now - timedelta(hours=MIN_AGE_HOURS)
    eligible: List[Dict[str, Any]] = []
    skipped_young = 0

    for rec in cache_records.values():
        if rec.get("source") != source_name:
            continue
        pub_dt = _parse_iso(rec.get("published_at"))
        if pub_dt and pub_dt > cutoff_mature:
            skipped_young += 1
            continue
        blended, all_time, momentum = _score_record(rec, now)
        eligible.append(
            {
                "language": rec["language"],
                "video_id": rec["video_id"],
                "title": rec.get("title", ""),
                "format": rec.get("format", "short"),
                "topic_bucket": rec.get("topic_bucket", "general_ancient_relic"),
                "views": int(rec.get("views") or 0),
                "likes": int(rec.get("likes") or 0),
                "comments": int(rec.get("comments") or 0),
                "avg_watch_sec": float(rec.get("avg_watch_sec") or 0.0),
                "blended_score": blended,
                "all_time_score": all_time,
                "momentum_score": momentum,
            }
        )

    bucket_scores: Dict[str, List[float]] = defaultdict(list)
    bucket_views: Dict[str, int] = defaultdict(int)
    by_lang: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for item in eligible:
        b = item["topic_bucket"]
        bucket_scores[b].append(item["blended_score"])
        bucket_views[b] += item["views"]
        by_lang[item["language"]].append(item)

    all_buckets = list(TOPIC_BUCKETS.keys()) + ["general_ancient_relic"]
    ranked_topics = []
    for b in all_buckets:
        sc_list = bucket_scores.get(b, [])
        avg_score = round(sum(sc_list) / len(sc_list), 2) if sc_list else 0.0
        ranked_topics.append(
            {
                "topic": b,
                "video_count": len(sc_list),
                "total_views": bucket_views.get(b, 0),
                "avg_blended_score": avg_score,
            }
        )
    ranked_topics.sort(key=lambda x: (x["avg_blended_score"], x["total_views"]), reverse=True)

    # Zero-cost rule-based weights: 75% top performers / 25% exploration
    positive = [t for t in ranked_topics if t["avg_blended_score"] > 0]
    top_count = max(1, min(3, len(positive))) if positive else 0
    top_topics = positive[:top_count]
    explore_topics = [t for t in ranked_topics if t not in top_topics]

    weights: Dict[str, float] = {}
    if top_topics:
        top_sum = sum(t["avg_blended_score"] for t in top_topics) or 1.0
        for t in top_topics:
            weights[t["topic"]] = round(TOP_SHARE * (t["avg_blended_score"] / top_sum), 4)
        exp_each = EXPLORE_SHARE / max(1, len(explore_topics))
        for t in explore_topics:
            weights[t["topic"]] = round(exp_each, 4)
    else:
        eq = round(1.0 / len(all_buckets), 4)
        weights = {b: eq for b in all_buckets}

    per_lang_top: Dict[str, List[Dict[str, Any]]] = {}
    for lang, items in sorted(by_lang.items()):
        items.sort(key=lambda x: (x["blended_score"], x["views"]), reverse=True)
        per_lang_top[lang] = [
            {
                "video_id": it["video_id"],
                "format": it["format"],
                "topic_bucket": it["topic_bucket"],
                "views": it["views"],
                "likes": it["likes"],
                "comments": it["comments"],
                "blended_score": it["blended_score"],
                "title": it["title"][:90],
            }
            for it in items[:3]
        ]

    return {
        "eligible_videos": len(eligible),
        "skipped_younger_than_48h": skipped_young,
        "total_views": sum(i["views"] for i in eligible),
        "top_performers_share": TOP_SHARE,
        "exploration_share": EXPLORE_SHARE,
        "topic_weights": weights,
        "ranked_topics": ranked_topics,
        "per_language_top": per_lang_top,
    }


def _write_report(
    yt_rank: Dict[str, Any],
    fb_rank: Dict[str, Any],
    yt_fetched: int,
    fb_fetched: int,
    errors: List[str],
    now_iso: str,
) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Relic Archive — Full-Archive Dual-Source Topic Audit Summary",
        "",
        f"- **Generated (UTC):** `{now_iso}`",
        f"- **Scoring Blend:** `70%` all-time views & retention/engagement + `30%` 7–14 day momentum",
        f"- **Weight Policy:** `75%` top performers / `25%` exploration (zero-cost rule-based)",
        f"- **Maturity Filter:** excluded videos younger than `48h`",
        f"- **Fetched This Run:** YouTube=`{yt_fetched}`, Facebook=`{fb_fetched}`",
        "",
        "## Channels (YouTube) — Top Topic Weights",
        f"- Eligible Videos: `{yt_rank['eligible_videos']}` (skipped `<48h`: `{yt_rank['skipped_younger_than_48h']}`) | Total Views: `{yt_rank['total_views']}`",
        "",
        "| Topic Bucket | Videos | Total Views | Avg Blended Score | Weight |",
        "|---|---:|---:|---:|---:|",
    ]
    for t in yt_rank["ranked_topics"]:
        w = yt_rank["topic_weights"].get(t["topic"], 0.0)
        lines.append(f"| `{t['topic']}` | {t['video_count']} | {t['total_views']} | {t['avg_blended_score']} | {w:.4f} |")

    lines.extend(
        [
            "",
            "## Pages (Facebook) — Top Topic Weights",
            f"- Eligible Videos: `{fb_rank['eligible_videos']}` (skipped `<48h`: `{fb_rank['skipped_younger_than_48h']}`) | Total Views: `{fb_rank['total_views']}`",
            "",
            "| Topic Bucket | Videos | Total Views | Avg Blended Score | Weight |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for t in fb_rank["ranked_topics"]:
        w = fb_rank["topic_weights"].get(t["topic"], 0.0)
        lines.append(f"| `{t['topic']}` | {t['video_count']} | {t['total_views']} | {t['avg_blended_score']} | {w:.4f} |")

    if errors:
        lines.extend(["", "## Non-Fatal Notes", *[f"- {e}" for e in errors]])

    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    now = _now_utc()
    now_iso = now.isoformat()
    channels = get_channels("all")
    cache = _load_cache()
    records = cache.setdefault("records", {})

    yt_fetched, yt_errs = _fetch_youtube_full_archive(channels, records, now_iso)
    fb_fetched, fb_errs = _fetch_facebook_full_archive(channels, records, now_iso)
    _save_cache(cache)

    yt_rank = _rank_source(records, "youtube", now)
    fb_rank = _rank_source(records, "facebook", now)

    weights_payload = {
        "project": "Relic Archive",
        "updated_at_utc": now_iso,
        "policy": {
            "blend": "70% all-time views & retention/engagement + 30% recent 7-14 day momentum",
            "min_age_hours": MIN_AGE_HOURS,
            "top_performers_share": TOP_SHARE,
            "exploration_share": EXPLORE_SHARE,
        },
        "channels": yt_rank,
        "pages": fb_rank,
    }
    WEIGHTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    WEIGHTS_PATH.write_text(json.dumps(weights_payload, indent=2, ensure_ascii=False), encoding="utf-8")

    all_errors = yt_errs + fb_errs
    _write_report(yt_rank, fb_rank, yt_fetched, fb_fetched, all_errors, now_iso)

    print(
        f"AUDIT_DONE | cache_records={len(records)} | yt_fetched={yt_fetched} "
        f"(eligible={yt_rank['eligible_videos']}, views={yt_rank['total_views']}) | "
        f"fb_fetched={fb_fetched} (eligible={fb_rank['eligible_videos']}, views={fb_rank['total_views']}) | "
        f"errors={len(all_errors)}"
    )
    if all_errors:
        print("NOTES:", all_errors)


if __name__ == "__main__":
    main()
