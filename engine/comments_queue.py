"""Smart First Comment Queue for scheduled YouTube Long & Facebook Reel/Long videos."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from engine.config import BASE_DIR, get_channels
from engine.playlists import get_cached_playlist_url

logger = logging.getLogger(__name__)

PENDING_COMMENTS_PATH = BASE_DIR / "data" / "pending_comments.json"
GRAPH_VERSION = "v21.0"
GRAPH_URL = f"https://graph.facebook.com/{GRAPH_VERSION}"
_QUEUE_LOCK = threading.Lock()

# Localized YouTube Long first comments (curiosity question + internal playlist link appended)
YT_COMMENT_TEMPLATES: Dict[str, str] = {
    "en": (
        "What detail about {topic} raised the biggest question for you? Share your theory below!\n"
        "Watch every full documentary in the series:"
    ),
    "es": (
        "¿Qué detalle sobre {topic} te pareció más inexplicable? ¡Comparte tu teoría abajo!\n"
        "Mira todos los documentales completos de esta serie:"
    ),
    "de": (
        "Welches Detail über {topic} wirft für dich die größte Frage auf? Schreib deine Theorie in die Kommentare!\n"
        "Alle vollständigen Dokumentationen dieser Reihe ansehen:"
    ),
    "fr": (
        "Quel détail sur {topic} vous intrigue le plus ? Partagez votre théorie ci-dessous !\n"
        "Regardez tous les documentaires complets de la série :"
    ),
    "pt": (
        "Qual detalhe sobre {topic} mais desafiou sua lógica? Deixe sua teoria nos comentários!\n"
        "Assista a todos os documentários completos da série:"
    ),
    "ja": (
        "「{topic}」の中で最も不可解だと感じた点は何ですか？ぜひコメントで考察を教えてください！\n"
        "シリーズの完全版ドキュメンタリー一覧はこちら："
    ),
    "ko": (
        "'{topic}'에서 가장 설명하기 어렵다고 느낀 단서는 무엇인가요? 여러분의 가설을 댓글로 남겨주세요!\n"
        "시리즈 전체 다큐멘터리 모아보기:"
    ),
    "hi": (
        "{topic} से जुड़ा कौन सा रहस्य आपको सबसे ज़्यादा हैरान करता है? नीचे कमेंट में अपनी राय बताएं!\n"
        "इस सीरीज़ की सभी पूरी डॉक्यूमेंट्री यहाँ देखें:"
    ),
}

# Localized Facebook Reel & Long first comments (viewer question + organic page follow, ZERO external URLs)
FB_COMMENT_TEMPLATES: Dict[str, str] = {
    "en": (
        "Do you think {topic} points to forgotten ancient engineering or something even older? "
        "Tell us what you think below, and follow the page for the next mystery!"
    ),
    "es": (
        "¿Crees que {topic} revela una ingeniería antigua olvidada? "
        "Cuéntanos tu opinión abajo y sigue la página para descubrir el próximo misterio."
    ),
    "de": (
        "Glaubst du, dass {topic} auf vergessene antike Technik hinweist? "
        "Schreib deine Meinung unten hinein und folge der Seite für das nächste Rätsel!"
    ),
    "fr": (
        "Pensez-vous que {topic} révèle une ingénierie antique oubliée ? "
        "Donnez votre avis ci-dessous et abonnez-vous à la page pour la prochaine enquête !"
    ),
    "pt": (
        "Você acha que {topic} revela uma engenharia antiga esquecida? "
        "Deixe sua opinião abaixo e siga a página para acompanhar o próximo mistério!"
    ),
    "ja": (
        "「{topic}」は失われた古代技術の証拠だと思いますか？"
        "ぜひコメントで意見を聞かせてください。次の謎も見逃さないようページのフォローをお願いします！"
    ),
    "ko": (
        "'{topic}'은(는) 잊혀진 고대 공학의 흔적일까요? "
        "여러분의 생각을 댓글로 남기고 페이지를 팔로우해 다음 미스터리도 확인하세요!"
    ),
    "hi": (
        "क्या आपको लगता है कि {topic} किसी भूली हुई प्राचीन तकनीक का सबूत है? "
        "नीचे अपनी राय लिखें और अगले रहस्य के लिए पेज को फॉलो करें!"
    ),
}


def _scrub_secret_like_text(msg: str) -> str:
    """Ensure no token/secret substrings ever appear in logs or Telegram alerts."""
    txt = str(msg or "")
    txt = re.sub(r"(access_token|refresh_token|client_secret|key|token)=([^&\s]+)", r"\1=[REDACTED]", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\b(EAA[A-Za-z0-9]{10,}|ya29\.[A-Za-z0-9_-]{10,}|1//[A-Za-z0-9_-]{10,}|ghp_[A-Za-z0-9]{10,})\b", "[REDACTED]", txt)
    return txt[:300]


def send_telegram_alert(message: str) -> None:
    """Send concise operational alert via existing Telegram bot setup (fails silently)."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": _scrub_secret_like_text(message)[:3800],
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
    except Exception:
        pass


def clean_localized_topic(topic_or_title: str) -> str:
    """Strip URLs, #Shorts, and 5-part series badges so titles read naturally as comment topics."""
    txt = re.sub(r"https?://\S+|www\.\S+", "", (topic_or_title or "")).strip()
    txt = re.sub(r"#shorts\b", "", txt, flags=re.IGNORECASE).strip()
    txt = re.sub(
        r"\s*(?:\([^)]*(?:/5|5부|全5回)[^)]*\)|(?:Part|Parte|Teil|Partie)\s*\d+/5|第\d+話/全5回|\d+부/5부)\s*$",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    txt = re.sub(r"\s{2,}", " ", txt).strip(" -|:")
    return txt or "this discovery"


def build_smart_first_comment(
    platform: str,
    language: str,
    topic: str,
    playlist_url: Optional[str] = None,
) -> str:
    """Build native, topic-specific first comment obeying platform link rules."""
    lang = (language or "en").lower()
    clean_topic = clean_localized_topic(topic)
    if platform == "youtube":
        tmpl = YT_COMMENT_TEMPLATES.get(lang, YT_COMMENT_TEMPLATES["en"])
        body = tmpl.format(topic=clean_topic)
        pl_url = playlist_url or get_cached_playlist_url(lang)
        if pl_url and pl_url.startswith("https://www.youtube.com/playlist?list="):
            return f"{body}\n{pl_url}"
        return body.splitlines()[0].strip()

    # Facebook Reel & Long: strictly NO YouTube or external URLs
    tmpl = FB_COMMENT_TEMPLATES.get(lang, FB_COMMENT_TEMPLATES["en"])
    comment = tmpl.format(topic=clean_topic)
    return re.sub(r"https?://\S+|www\.\S+", "", comment).strip()


def _parse_utc(dt_str: str) -> Optional[datetime]:
    if not dt_str:
        return None
    try:
        norm = str(dt_str).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def load_pending_comments(queue_path: Path = PENDING_COMMENTS_PATH) -> List[Dict[str, Any]]:
    try:
        if queue_path.exists():
            data = json.loads(queue_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [item for item in data if isinstance(item, dict)]
    except Exception as exc:
        logger.warning("Could not read pending comments queue %s: %s", queue_path, exc)
    return []


def save_pending_comments(
    items: List[Dict[str, Any]],
    queue_path: Path = PENDING_COMMENTS_PATH,
) -> None:
    """Save queue keeping strictly public fields only (never secrets or tokens)."""
    try:
        queue_path.parent.mkdir(parents=True, exist_ok=True)
        sanitized: List[Dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            vid = str(item.get("video_id", "")).strip()
            plat = str(item.get("platform", "")).strip().lower()
            if not vid or plat not in {"youtube", "facebook"}:
                continue
            sanitized.append(
                {
                    "id": str(item.get("id") or uuid.uuid4().hex[:12]),
                    "platform": plat,
                    "lang": str(item.get("lang", "en")).lower(),
                    "video_id": vid,
                    "publish_at_utc": str(item.get("publish_at_utc", "")),
                    "comment_text": str(item.get("comment_text", ""))[:1800],
                    "retry_count": int(item.get("retry_count", 0)),
                }
            )
        tmp = queue_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(sanitized, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(queue_path)
    except Exception as exc:
        logger.warning("Could not save pending comments queue %s: %s", queue_path, exc)


def enqueue_pending_comment(
    platform: str,
    language: str,
    video_id: Optional[str],
    publish_at_utc: Optional[str],
    topic: str,
    format_type: str,
    playlist_url: Optional[str] = None,
    queue_path: Path = PENDING_COMMENTS_PATH,
) -> bool:
    """
    Enqueue a smart first comment ONLY for successful uploads:
    - YouTube: medium & deep_dive Long videos ONLY (never Shorts)
    - Facebook: Reels (short) AND Long (medium & deep_dive)
    """
    plat = (platform or "").lower().strip()
    if not video_id or not str(video_id).strip() or not publish_at_utc:
        return False
    if plat == "youtube" and format_type == "short":
        return False
    if plat not in {"youtube", "facebook"}:
        return False

    comment_text = build_smart_first_comment(
        platform=plat,
        language=language,
        topic=topic,
        playlist_url=playlist_url,
    )
    if not comment_text:
        return False

    try:
        with _QUEUE_LOCK:
            queue = load_pending_comments(queue_path)
            if any(
                q.get("platform") == plat and q.get("video_id") == str(video_id).strip()
                for q in queue
            ):
                return False
            queue.append(
                {
                    "id": uuid.uuid4().hex[:12],
                    "platform": plat,
                    "lang": (language or "en").lower(),
                    "video_id": str(video_id).strip(),
                    "publish_at_utc": str(publish_at_utc).strip(),
                    "comment_text": comment_text,
                    "retry_count": 0,
                }
            )
            save_pending_comments(queue, queue_path)
        return True
    except Exception as exc:
        logger.warning("Failed enqueueing first comment for %s/%s: %s", plat, language, exc)
        return False


def _is_permission_error(err_str: str) -> bool:
    lower = (err_str or "").lower()
    markers = (
        "insufficientpermissions",
        "insufficient permission",
        "insufficient authentication scopes",
        "insufficient_scope",
        "youtube.force-ssl",
        "oauthexception",
        "(#200)",
        "pages_manage_engagement",
        "pages_read_user_content",
        "invalid_grant",
        "permissions error",
    )
    return any(m in lower for m in markers)


def _should_send_scope_alert(
    queue_path: Path,
    platform: str,
    now_utc: datetime,
    cooldown_hours: int = 168,
) -> bool:
    """Rate-limit permission/scope Telegram alerts to at most once per platform per 7 days."""
    alert_file = queue_path.parent / "comment_scope_alerts.json"
    data: Dict[str, str] = {}
    try:
        if alert_file.exists():
            parsed = json.loads(alert_file.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                data = {str(k): str(v) for k, v in parsed.items()}
    except Exception:
        data = {}

    last_dt = _parse_utc(data.get(platform, ""))
    if last_dt is not None and (now_utc - last_dt) < timedelta(hours=cooldown_hours):
        return False

    data[platform] = now_utc.isoformat()
    try:
        alert_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = alert_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(alert_file)
    except Exception:
        pass
    return True


def _is_deleted_or_unavailable_error(err_str: str) -> bool:
    lower = (err_str or "").lower()
    markers = (
        "videonotfound",
        "commentsdisabled",
        "does not exist",
        "unsupported post request",
        "object with id",
        "cannot be found",
        "video not found",
    )
    return any(m in lower for m in markers)


def _youtube_already_commented(youtube: Any, my_channel_id: str, video_id: str) -> bool:
    """Return True if our own channel already has a top-level comment on this video."""
    if not my_channel_id:
        return False
    try:
        resp = youtube.commentThreads().list(
            part="snippet",
            videoId=video_id,
            maxResults=50,
            textFormat="plainText",
        ).execute()
        for item in resp.get("items") or []:
            top = (item.get("snippet") or {}).get("topLevelComment") or {}
            author_id = ((top.get("snippet") or {}).get("authorChannelId") or {}).get("value", "")
            if author_id == my_channel_id:
                return True
    except Exception:
        pass
    return False


def _post_youtube_comment(channel: Dict[str, Any], video_id: str, comment_text: str) -> None:
    refresh_token = os.getenv(channel["youtube_token_env"], "").strip()
    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    if not (refresh_token and client_id and client_secret):
        raise RuntimeError("insufficientPermissions: Missing YouTube OAuth credentials")

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=[
            "https://www.googleapis.com/auth/youtube.upload",
            "https://www.googleapis.com/auth/youtube",
            "https://www.googleapis.com/auth/youtube.readonly",
            "https://www.googleapis.com/auth/youtube.force-ssl",
        ],
    )
    creds.refresh(Request())
    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)

    # Verify video is already public (never mark/drop while still private/scheduled)
    try:
        v_resp = youtube.videos().list(part="status", id=video_id).execute()
        v_items = v_resp.get("items") or []
        if v_items:
            priv = (v_items[0].get("status") or {}).get("privacyStatus", "public")
            if priv != "public":
                raise RuntimeError(f"Video {video_id} still {priv} — keep pending")
    except RuntimeError:
        raise
    except Exception:
        pass

    # Pre-post duplicate check: skip insert if our own channel already commented
    my_channel_id = ""
    try:
        mine = youtube.channels().list(part="id", mine=True).execute()
        items = mine.get("items") or []
        if items:
            my_channel_id = str(items[0].get("id", "")).strip()
    except Exception:
        pass
    if _youtube_already_commented(youtube, my_channel_id, video_id):
        logger.info("Skipping duplicate YT comment for %s (%s): already commented.", video_id, channel["language"])
        return

    youtube.commentThreads().insert(
        part="snippet",
        body={
            "snippet": {
                "videoId": video_id,
                "topLevelComment": {
                    "snippet": {
                        "textOriginal": comment_text,
                    }
                },
            }
        },
    ).execute()


def _facebook_already_commented(page_id: str, page_token: str, video_id: str) -> bool:
    """Return True if our own Page ID already commented on this post/video."""
    if not page_id:
        return False
    try:
        resp = requests.get(
            f"{GRAPH_URL}/{video_id}/comments",
            params={"fields": "id,from", "limit": 50, "access_token": page_token},
            timeout=20,
        )
        if resp.ok:
            for c in (resp.json() or {}).get("data") or []:
                if str((c.get("from") or {}).get("id", "")) == str(page_id):
                    return True
    except Exception:
        pass
    return False


def _post_facebook_comment(channel: Dict[str, Any], video_id: str, comment_text: str) -> None:
    page_token = os.getenv(channel["fb_token_env"], "").strip()
    page_id = os.getenv(channel["fb_page_id_env"], "").strip()
    if not page_token:
        raise RuntimeError("pages_manage_engagement missing: Facebook token not configured")

    target_id = video_id
    # Check publish state & resolve post_id fallback for Reels/Videos
    try:
        meta_r = requests.get(
            f"{GRAPH_URL}/{video_id}",
            params={"fields": "id,published,post_id", "access_token": page_token},
            timeout=15,
        )
        if meta_r.ok:
            meta = meta_r.json() or {}
            if meta.get("published") is False:
                raise RuntimeError(f"FB video {video_id} still scheduled/unpublished — keep pending")
            if meta.get("post_id"):
                # Keep video_id primary; store post_id as fallback if needed
                fb_post_id = str(meta["post_id"])
            else:
                fb_post_id = ""
        else:
            fb_post_id = ""
    except RuntimeError:
        raise
    except Exception:
        fb_post_id = ""

    if _facebook_already_commented(page_id, page_token, target_id) or (
        fb_post_id and _facebook_already_commented(page_id, page_token, fb_post_id)
    ):
        logger.info("Skipping duplicate FB comment for %s (%s): already commented.", video_id, channel["language"])
        return

    resp = requests.post(
        f"{GRAPH_URL}/{target_id}/comments",
        data={"message": comment_text, "access_token": page_token},
        timeout=30,
    )
    if not resp.ok and fb_post_id and fb_post_id != target_id:
        resp2 = requests.post(
            f"{GRAPH_URL}/{fb_post_id}/comments",
            data={"message": comment_text, "access_token": page_token},
            timeout=30,
        )
        if resp2.ok:
            return
    if not resp.ok:
        raise RuntimeError(f"FB HTTP {resp.status_code}: {_scrub_secret_like_text(resp.text)}")


def process_pending_comments(
    queue_path: Path = PENDING_COMMENTS_PATH,
    now_utc: Optional[datetime] = None,
) -> Dict[str, int]:
    """
    Post queued first comments >= 2 minutes after publish_at_utc.
    Cleans up posted, >24h expired, deleted, permission-failed, and max-retried items safely.
    """
    stats = {"checked": 0, "posted": 0, "waiting": 0, "expired": 0, "removed": 0, "retried": 0}
    now = now_utc or datetime.now(timezone.utc)
    channels_by_lang = {c["language"]: c for c in get_channels("all")}

    with _QUEUE_LOCK:
        queue = load_pending_comments(queue_path)
        if not queue:
            return stats

        remaining: List[Dict[str, Any]] = []
        for item in queue:
            stats["checked"] += 1
            plat = str(item.get("platform", "")).lower()
            lang = str(item.get("lang", "en")).lower()
            vid = str(item.get("video_id", "")).strip()
            comment_text = str(item.get("comment_text", "")).strip()
            pub_dt = _parse_utc(str(item.get("publish_at_utc", "")))

            if not vid or not comment_text or pub_dt is None:
                stats["removed"] += 1
                continue

            # Drop after 24 hours past publish_at_utc
            if now - pub_dt >= timedelta(hours=24):
                stats["expired"] += 1
                continue

            # Wait until at least 2 minutes after scheduled publish_at_utc
            if now < pub_dt + timedelta(minutes=2):
                stats["waiting"] += 1
                remaining.append(item)
                continue

            channel = channels_by_lang.get(lang)
            if not channel:
                stats["removed"] += 1
                continue

            try:
                if plat == "youtube":
                    _post_youtube_comment(channel, vid, comment_text)
                elif plat == "facebook":
                    _post_facebook_comment(channel, vid, comment_text)
                else:
                    stats["removed"] += 1
                    continue
                stats["posted"] += 1
            except Exception as exc:
                safe_err = _scrub_secret_like_text(str(exc))
                is_still_pending = any(
                    m in safe_err.lower()
                    for m in ("still private", "still scheduled", "still unpublished", "keep pending", "processing")
                )
                if is_still_pending:
                    # Never drop or count against retries while video is genuinely still scheduled/private
                    remaining.append(item)
                    stats["waiting"] += 1
                    continue

                retries = int(item.get("retry_count", 0)) + 1
                item["retry_count"] = retries

                if _is_deleted_or_unavailable_error(safe_err) and (now - pub_dt >= timedelta(hours=3) or retries >= 5):
                    logger.info("Removing deleted/unavailable %s/%s (%s) from comment queue.", plat, lang, vid)
                    stats["removed"] += 1
                    continue

                if _is_permission_error(safe_err) or retries >= 5:
                    should_alert = True
                    if _is_permission_error(safe_err):
                        should_alert = _should_send_scope_alert(queue_path, plat, now)
                    if should_alert:
                        hint = (
                            "Fix: Re-authorize YouTube channels using scripts/auth_youtube_channels.py (needs youtube.force-ssl scope)."
                            if plat == "youtube"
                            else "Fix: Facebook API comments require Meta App Review approval for pages_manage_engagement & pages_read_user_content."
                        )
                        try:
                            send_telegram_alert(
                                f"⚠️ First Comment Failed ({plat.upper()} / {lang.upper()})\n"
                                f"Video ID: {vid}\n"
                                f"Error: {safe_err[:160]}\n"
                                f"{hint}"
                            )
                        except Exception:
                            pass
                    stats["removed"] += 1
                    continue

                stats["retried"] += 1
                remaining.append(item)

        save_pending_comments(remaining, queue_path)
    return stats
