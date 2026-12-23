"""Smart First Comment Queue for scheduled YouTube Long & Facebook Reel/Long videos."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from engine.config import (
    BASE_DIR,
    ENABLE_YOUTUBE_AUTO_COMMENT,
    LOCAL_DB_PATH,
    get_channels,
)
from engine.db import DatabaseClient
from engine.playlists import get_cached_playlist_url

logger = logging.getLogger(__name__)

PENDING_COMMENTS_PATH = BASE_DIR / "data" / "pending_comments.json"
RECENT_COMMENTS_PATH = BASE_DIR / "data" / "recent_comments.json"
GRAPH_VERSION = "v21.0"
GRAPH_URL = f"https://graph.facebook.com/{GRAPH_VERSION}"
_QUEUE_LOCK = threading.Lock()

# Varied, respectful & thoughtful localized YouTube Long comment styles (playlist CTA appended)
YT_COMMENT_VARIANTS: Dict[str, List[str]] = {
    "en": [
        "Which clue surrounding {topic} stands out as the hardest to explain with conventional timelines?",
        "Could {topic} point to a lost engineering tradition, or an environmental shift history overlooked?",
        "At what moment in {topic} did the official explanation stop adding up for you?",
        "If archaeologists uncovered one more intact layer around {topic}, what evidence would you hope to see?",
        "Comparing {topic} to other megalithic sites—what parallel strikes you the most?",
    ],
    "es": [
        "¿Qué detalle sobre {topic} te resulta más difícil de encajar en la cronología tradicional?",
        "¿Crees que {topic} oculta una técnica constructiva olvidada o un registro mal interpretado?",
        "En esta investigación sobre {topic}, ¿cuál fue el dato que más cambió tu perspectiva?",
        "Si se hallara una nueva cámara intacta vinculada a {topic}, ¿qué esperas que revele?",
        "Al comparar {topic} con otros vestigios antiguos, ¿qué coincidencia te parece más reveladora?",
    ],
    "de": [
        "Welches Detail rund um {topic} lässt sich mit der herkömmlichen Geschichtsschreibung am schwersten erklären?",
        "Deutet {topic} auf ein vergessenes Handwerkswissen hin oder auf eine bislang übersehene Epoche?",
        "An welchem Punkt der Analyse zu {topic} kamen dir die größten Zweifel an der Standardtheorie?",
        "Wenn bei {topic} noch eine unberührte Kammer entdeckt würde – welchen Beweis würdest du erwarten?",
        "Welche Parallele fällt dir beim Vergleich von {topic} mit anderen antiken Stätten am meisten auf?",
    ],
    "fr": [
        "Quel indice lié à {topic} vous semble le plus difficile à concilier avec la chronologie officielle ?",
        "Selon vous, {topic} témoigne-t-il d'un savoir-faire perdu ou d'un chapitre encore mal daté ?",
        "À quel moment de l'enquête sur {topic} le mystère vous a-t-il paru le plus frappant ?",
        "Si une nouvelle couche archéologique intacte était mise au jour autour de {topic}, qu'aimerais-tu y découvrir ?",
        "En comparant {topic} à d'autres sites anciens, quelle ressemblance vous intrigue le plus ?",
    ],
    "pt": [
        "Qual evidência em {topic} parece mais difícil de explicar pela linha do tempo tradicional?",
        "Você acredita que {topic} guarda vestígios de uma engenharia esquecida ou de uma era mal datada?",
        "Qual parte da investigação sobre {topic} mais desafiou o que você já conhecia sobre a antiguidade?",
        "Se uma nova câmara intacta fosse encontrada em {topic}, o que você gostaria que revelasse?",
        "Comparando {topic} com outros monumentos antigos, qual semelhança chama mais sua atenção?",
    ],
    "ja": [
        "「{topic}」の検証の中で、従来の歴史観では最も説明がつかないと感じた点はどこでしたか？",
        "「{topic}」は失われた古代技術の痕跡でしょうか、それとも私たちがまだ知らない時代の記録でしょうか？",
        "今回の「{topic}」の調査で、最も印象に残った不可解な事実をぜひ教えてください。",
        "もし「{topic}」の周辺から未発掘の層が見つかったら、どんな発見を期待しますか？",
        "「{topic}」と世界の他の古代遺跡を比べたとき、どのような共通点が気になりますか？",
    ],
    "ko": [
        "'{topic}'에 관한 단서 중 기존의 역사 연대기로 설명하기 가장 어려운 부분은 무엇이라고 보시나요?",
        "'{topic}'은(는) 잊혀진 고대 공학의 산물일까요, 아니면 아직 기록되지 않은 시대의 흔적일까요?",
        "이번 '{topic}' 탐구에서 가장 의문이 깊었던 대목을 댓글로 나눠주세요.",
        "만약 '{topic}'에서 온전한 미공개 유구가 추가로 발견된다면 어떤 단서가 나오길 기대하시나요?",
        "'{topic}'을(를) 다른 고대 거석 유적과 비교했을 때 가장 눈에 띄는 공통점은 무엇인가요?",
    ],
}

YT_PLAYLIST_CTAS: Dict[str, List[str]] = {
    "en": [
        "Explore the full documentary archive here:",
        "Continue through every full investigation in this playlist:",
        "Watch all complete episodes in the series:",
    ],
    "es": [
        "Explora el archivo completo de documentales aquí:",
        "Continúa viendo todas las investigaciones completas:",
        "Mira la serie completa de documentales aquí:",
    ],
    "de": [
        "Alle vollständigen Dokumentationen im Archiv findest du hier:",
        "Entdecke hier alle langen Analysen dieser Reihe:",
        "Zur kompletten Dokumentations-Playlist:",
    ],
    "fr": [
        "Retrouvez toutes les enquêtes complètes dans cette playlist :",
        "Explorez l'archive intégrale des documentaires ici :",
        "Poursuivez la série complète ici :",
    ],
    "pt": [
        "Explore o arquivo completo de documentários aqui:",
        "Continue assistindo a todas as investigações completas:",
        "Veja toda a série de documentários nesta playlist:",
    ],
    "ja": [
        "シリーズの完全版ドキュメンタリー一覧はこちら：",
        "全編アーカイブの再生リストはこちらからご覧いただけます：",
        "未解決ミステリーの長編調査をまとめて視聴：",
    ],
    "ko": [
        "시리즈 전체 다큐멘터리 모아보기:",
        "완전판 미스터리 아카이브 재생목록:",
        "전체 심층 조사 영상 이어서 보기:",
    ],
}

# Varied, thoughtful Facebook Reel & Long first comments (strictly ZERO external URLs)
FB_COMMENT_VARIANTS: Dict[str, List[str]] = {
    "en": [
        "What strikes you most about {topic}—the sheer precision involved or the unanswered timeline? Share your perspective below.",
        "Do you lean toward a forgotten practical technique behind {topic}, or something history missed altogether? Tell us in the comments.",
        "Looking closely at {topic}, which single detail changes how you view ancient builders?",
        "If scientists re-examined {topic} with fresh scans today, what mystery do you think they would uncover first?",
        "Is {topic} an isolated anomaly, or part of a much older global pattern? Let's discuss below.",
    ],
    "es": [
        "¿Qué te sorprende más de {topic}: la precisión técnica o el misterio de su antigüedad? Comparte tu opinión abajo.",
        "¿Crees que {topic} responde a un método perdido o a un capítulo olvidado de la historia? Te leemos en los comentarios.",
        "Observando {topic} de cerca, ¿qué detalle cambia tu forma de ver a las civilizaciones antiguas?",
        "Si hoy se volviera a analizar {topic} con tecnología moderna, ¿qué secreto crees que saldría a la luz?",
        "¿Consideras que {topic} es un caso aislado o parte de un patrón global más antiguo? Opina abajo.",
    ],
    "de": [
        "Was beeindruckt dich bei {topic} am meisten – die Präzision oder die offenen Fragen zur Datierung? Schreib deine Sichtweise unten.",
        "Steckt hinter {topic} eher eine verlorene Handwerkstechnik oder ein übersehenes Kapitel der Menschheitsgeschichte?",
        "Welches Detail rund um {topic} verändert deinen Blick auf die Baumeister der Antike?",
        "Was würde man bei {topic} wohl zuerst entdecken, wenn man die Stätte heute völlig neu vermessen würde?",
        "Ist {topic} ein einzelnes Rätsel oder Teil eines viel älteren weltweiten Musters? Diskutiere mit.",
    ],
    "fr": [
        "Qu'est-ce qui vous marque le plus dans {topic} : la précision technique ou l'énigme de sa datation ? Partagez votre avis ci-dessous.",
        "Selon vous, {topic} relève-t-il d'un savoir-faire oublié ou d'une page méconnue de l'histoire ?",
        "En observant {topic} de plus près, quel indice remet le plus en question nos certitudes sur l'Antiquité ?",
        "Si de nouvelles analyses étaient menées sur {topic}, quelle révélation vous semblerait la plus probable ?",
        "Pensez-vous que {topic} soit un cas unique ou l'indice d'un héritage ancien plus vaste ?",
    ],
    "pt": [
        "O que mais chama sua atenção em {topic}: a precisão envolvida ou o mistério da datação? Compartilhe sua visão abaixo.",
        "Você acha que {topic} revela uma técnica perdida ou um capítulo esquecido da história antiga? Conte nos comentários.",
        "Olhando de perto para {topic}, qual detalhe muda sua percepção sobre os antigos construtores?",
        "Se novas varreduras fossem feitas hoje em {topic}, qual segredo você acredita que surgiria primeiro?",
        "Você vê {topic} como um enigma isolado ou parte de um padrão global muito mais antigo?",
    ],
    "ja": [
        "「{topic}」で最も注目すべきなのは技術の精密さでしょうか、それとも時代の謎でしょうか？ぜひご意見をお聞かせください。",
        "「{topic}」の背景には失われた実用的技術があると思いますか、それとも歴史から抜け落ちた真実でしょうか？",
        "「{topic}」を詳しく見ていくと、どの事実が一番これまでの歴史観を揺さぶりますか？",
        "もし最新の技術で「{topic}」を再調査したら、最初にどんな新事実が見つかると思いますか？",
        "「{topic}」は単独のミステリーだと思いますか、それとも世界中の古代遺跡とつながる手がかりでしょうか？",
    ],
    "ko": [
        "'{topic}'에서 가장 놀라운 점은 정교한 기술일까요, 아니면 풀리지 않은 연대의 비밀일까요? 생각을 나눠주세요.",
        "'{topic}'의 이면에는 잊혀진 고대 공법이 있을까요, 아니면 역사가 놓친 또 다른 이야기가 있을까요?",
        "'{topic}'을(를) 자세히 들여다보면 어떤 단서가 고대 문명에 대한 시각을 가장 크게 바꾸나요?",
        "최신 장비로 '{topic}'을(를) 다시 정밀 조사한다면 가장 먼저 어떤 비밀이 밝혀질까요?",
        "'{topic}'은(는) 우연한 유물일까요, 아니면 더 오래된 고대 네트워크의 흔적일까요? 의견을 들려주세요.",
    ],
}

# Keep backward-compatible dictionary names referencing first variant if imported externally
YT_COMMENT_TEMPLATES: Dict[str, str] = {k: v[0] for k, v in YT_COMMENT_VARIANTS.items()}
FB_COMMENT_TEMPLATES: Dict[str, str] = {k: v[0] for k, v in FB_COMMENT_VARIANTS.items()}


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


def _recent_comments_file(queue_path: Path) -> Path:
    if queue_path == PENDING_COMMENTS_PATH:
        return RECENT_COMMENTS_PATH
    return queue_path.parent / "recent_comments.json"


def _load_recent_raw(queue_path: Path) -> Dict[str, Any]:
    path = _recent_comments_file(queue_path)
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _write_recent_raw(queue_path: Path, data: Dict[str, Any]) -> None:
    path = _recent_comments_file(queue_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _load_recent_comments(queue_path: Path) -> Dict[str, List[str]]:
    raw = _load_recent_raw(queue_path)
    return {
        str(k): [str(x) for x in v if x]
        for k, v in raw.items()
        if isinstance(v, list) and k != "_catchup_done"
    }


def _record_recent_comment(queue_path: Path, platform: str, language: str, text: str) -> None:
    data = _load_recent_raw(queue_path)
    key = f"{platform}_{language}".lower()
    raw_entries = data.get(key)
    entries = [str(x) for x in raw_entries if x] if isinstance(raw_entries, list) else []
    lead = (text or "").splitlines()[0].strip()
    entries.append(lead[:240])
    data[key] = entries[-8:]
    _write_recent_raw(queue_path, data)


def _load_catchup_done(queue_path: Path) -> Dict[str, str]:
    raw = _load_recent_raw(queue_path).get("_catchup_done")
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    return {}


def _mark_catchup_done_and_prune(
    queue_path: Path,
    completed_keys: List[str],
    now_utc: datetime,
    retention_hours: int = 72,
) -> None:
    """Record verified/commented keys and auto-clean records older than 72 hours."""
    data = _load_recent_raw(queue_path)
    done_raw = data.get("_catchup_done")
    done_map: Dict[str, str] = (
        {str(k): str(v) for k, v in done_raw.items()} if isinstance(done_raw, dict) else {}
    )
    now_iso = now_utc.isoformat()
    for k in completed_keys:
        done_map[k] = now_iso

    cutoff = now_utc - timedelta(hours=retention_hours)
    pruned: Dict[str, str] = {}
    for k, ts_str in done_map.items():
        dt = _parse_utc(ts_str)
        if dt is not None and dt >= cutoff:
            pruned[k] = ts_str

    if pruned != done_map or completed_keys:
        data["_catchup_done"] = pruned
        _write_recent_raw(queue_path, data)


def _is_too_similar_to_recent(candidate_lead: str, recent_leads: List[str]) -> bool:
    norm_cand = re.sub(r"[^\w\s]", " ", (candidate_lead or "").lower()).strip()
    for prev in recent_leads[-4:]:
        norm_prev = re.sub(r"[^\w\s]", " ", (prev or "").lower()).strip()
        if not norm_prev:
            continue
        if norm_cand == norm_prev or SequenceMatcher(None, norm_cand, norm_prev).ratio() >= 0.58:
            return True
    return False


def build_smart_first_comment(
    platform: str,
    language: str,
    topic: str,
    playlist_url: Optional[str] = None,
    custom_comment: Optional[str] = None,
    recent_comments: Optional[List[str]] = None,
) -> str:
    """
    Build a unique, thoughtful, topic-tailored first comment per video.
    Uses script-generated `custom_comment` first (if distinct from recent comments),
    otherwise rotates through 5 distinct localized structures avoiding consecutive repeats.
    """
    lang = (language or "en").lower()
    clean_topic = clean_localized_topic(topic)
    recent_list = recent_comments or []

    # 1. Prefer topic-specific AI comment generated uniquely with this video's script
    chosen_lead = ""
    if custom_comment and str(custom_comment).strip():
        cand = re.sub(r"https?://\S+|www\.\S+", "", str(custom_comment)).strip()
        cand = re.sub(r"\s{2,}", " ", cand).strip()
        if len(cand) >= 15 and not _is_too_similar_to_recent(cand, recent_list):
            chosen_lead = cand

    # 2. Fallback: pick first non-similar variant across 5 distinct structures
    variants = (
        YT_COMMENT_VARIANTS.get(lang, YT_COMMENT_VARIANTS["en"])
        if platform == "youtube"
        else FB_COMMENT_VARIANTS.get(lang, FB_COMMENT_VARIANTS["en"])
    )
    if not chosen_lead:
        start_offset = len(recent_list) % len(variants)
        ordered = variants[start_offset:] + variants[:start_offset]
        for tmpl in ordered:
            cand = tmpl.format(topic=clean_topic)
            if not _is_too_similar_to_recent(cand, recent_list):
                chosen_lead = cand
                break
        if not chosen_lead:
            chosen_lead = ordered[0].format(topic=clean_topic)

    if platform == "youtube":
        pl_url = playlist_url or get_cached_playlist_url(lang)
        if pl_url and pl_url.startswith("https://www.youtube.com/playlist?list="):
            ctas = YT_PLAYLIST_CTAS.get(lang, YT_PLAYLIST_CTAS["en"])
            cta = ctas[len(recent_list) % len(ctas)]
            return f"{chosen_lead}\n{cta}\n{pl_url}"
        return chosen_lead

    # Facebook Reel & Long: strictly NO YouTube or external URLs
    return re.sub(r"https?://\S+|www\.\S+", "", chosen_lead).strip()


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
    custom_comment: Optional[str] = None,
) -> bool:
    """
    Enqueue a smart first comment ONLY for successful uploads:
    - YouTube: medium & deep_dive Long videos ONLY (never Shorts)
    - Facebook: Reels (short) AND Long (medium & deep_dive)
    """
    plat = (platform or "").lower().strip()
    if not video_id or not str(video_id).strip() or not publish_at_utc:
        return False
    if plat == "youtube" and not ENABLE_YOUTUBE_AUTO_COMMENT:
        return False
    if plat == "youtube" and format_type == "short":
        return False
    if plat not in {"youtube", "facebook"}:
        return False

    try:
        with _QUEUE_LOCK:
            db_client = (
                DatabaseClient(local_path=LOCAL_DB_PATH, use_supabase=False)
                if queue_path == PENDING_COMMENTS_PATH
                else None
            )
            if db_client and db_client.is_video_commented(plat, str(video_id).strip()):
                return False
            queue = load_pending_comments(queue_path)
            if any(
                q.get("platform") == plat and q.get("video_id") == str(video_id).strip()
                for q in queue
            ):
                return False
            recent_map = _load_recent_comments(queue_path)
            key = f"{plat}_{language}".lower()
            recent_list = list(recent_map.get(key, []))
            recent_list.extend(
                str(q.get("comment_text", "")).splitlines()[0]
                for q in queue
                if q.get("platform") == plat and q.get("lang") == language.lower()
            )
            comment_text = build_smart_first_comment(
                platform=plat,
                language=language,
                topic=topic,
                playlist_url=playlist_url,
                custom_comment=custom_comment,
                recent_comments=recent_list,
            )
            if not comment_text:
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
            _record_recent_comment(queue_path, plat, language, comment_text)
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


def catchup_recent_published_comments(
    queue_path: Path = PENDING_COMMENTS_PATH,
    history_path: Optional[Path] = None,
    now_utc: Optional[datetime] = None,
    lookback_hours: int = 48,
) -> int:
    """
    48-hour catch-up scan over history.json entries:
    Finds any published entry from the last `lookback_hours` (at least 3m past publish_at_utc)
    that is missing from both `pending_comments.json` and `_catchup_done` and enqueues it cleanly:
    - Facebook: all formats (Reels + Long)
    - YouTube: Long videos ONLY (medium & deep_dive; never Shorts)
    """
    now = now_utc or datetime.now(timezone.utc)
    if history_path is None:
        if queue_path != PENDING_COMMENTS_PATH:
            return 0
        history_path = BASE_DIR / "data" / "history.json"
    if not history_path.exists():
        return 0

    try:
        hist_data = json.loads(history_path.read_text(encoding="utf-8"))
        entries = hist_data.get("entries") or []
    except Exception:
        return 0

    queue = load_pending_comments(queue_path)
    queued_pairs = {
        (str(q.get("platform", "")).lower(), str(q.get("video_id", "")).strip())
        for q in queue
    }
    done_map = _load_catchup_done(queue_path)
    recent_map = _load_recent_comments(queue_path)
    min_pub = now - timedelta(hours=lookback_hours)
    max_pub = now - timedelta(minutes=3)

    added = 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        lang = str(entry.get("language", "")).lower().strip()
        fmt = str(entry.get("format_type", "")).lower().strip()
        pub_dt = _parse_utc(str(entry.get("publish_at_utc", "")))
        if not lang or pub_dt is None or not (min_pub <= pub_dt <= max_pub):
            continue

        raw_topic = str(entry.get("topic", "")).strip()
        raw_title = str(entry.get("title", "")).strip()
        comment_topic = raw_topic if lang == "en" else (clean_localized_topic(raw_title) or raw_topic)

        targets = []
        fb_vid = str(entry.get("facebook_video_id") or "").strip()
        if fb_vid:
            targets.append(("facebook", fb_vid))
        yt_vid = str(entry.get("youtube_video_id") or "").strip()
        if yt_vid and fmt != "short":
            targets.append(("youtube", yt_vid))

        for plat, vid in targets:
            done_key = f"{plat}:{vid}"
            if (plat, vid) in queued_pairs or done_key in done_map:
                continue
            key = f"{plat}_{lang}"
            recent_list = list(recent_map.get(key, []))
            recent_list.extend(
                str(q.get("comment_text", "")).splitlines()[0]
                for q in queue
                if q.get("platform") == plat and q.get("lang") == lang
            )
            comment_text = build_smart_first_comment(
                platform=plat,
                language=lang,
                topic=comment_topic,
                recent_comments=recent_list,
            )
            if not comment_text:
                continue
            queue.append(
                {
                    "id": uuid.uuid4().hex[:12],
                    "platform": plat,
                    "lang": lang,
                    "video_id": vid,
                    "publish_at_utc": pub_dt.isoformat(),
                    "comment_text": comment_text,
                    "retry_count": 0,
                }
            )
            queued_pairs.add((plat, vid))
            recent_map.setdefault(key, []).append(comment_text.splitlines()[0][:240])
            _record_recent_comment(queue_path, plat, lang, comment_text)
            added += 1

    if added:
        save_pending_comments(queue, queue_path)
    return added


def process_pending_comments(
    queue_path: Path = PENDING_COMMENTS_PATH,
    now_utc: Optional[datetime] = None,
    history_path: Optional[Path] = None,
) -> Dict[str, int]:
    """
    1. Run 48-hour catch-up scan for any missed eligible published videos.
    2. Post queued first comments >= 2 minutes after publish_at_utc.
    3. Auto-clean posted, >72h expired, deleted, permission-failed, and max-retried items safely.
    """
    stats = {
        "catchup_added": 0,
        "checked": 0,
        "posted": 0,
        "waiting": 0,
        "expired": 0,
        "removed": 0,
        "retried": 0,
    }
    now = now_utc or datetime.now(timezone.utc)
    channels_by_lang = {c["language"]: c for c in get_channels("all")}
    completed_keys: List[str] = []
    db_client = (
        DatabaseClient(local_path=LOCAL_DB_PATH, use_supabase=False)
        if queue_path == PENDING_COMMENTS_PATH
        else None
    )

    with _QUEUE_LOCK:
        try:
            stats["catchup_added"] = catchup_recent_published_comments(
                queue_path=queue_path,
                history_path=history_path,
                now_utc=now,
                lookback_hours=48,
            )
        except Exception as cu_exc:
            logger.warning("48h catch-up scan skipped: %s", cu_exc)

        queue = load_pending_comments(queue_path)
        if not queue:
            _mark_catchup_done_and_prune(queue_path, [], now, retention_hours=72)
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

            # Zero-duplicate lock from local_db.json
            if db_client and db_client.is_video_commented(plat, vid):
                logger.info("DB duplicate guard: %s/%s (%s) already commented — cleaning from queue.", plat, lang, vid)
                stats["removed"] += 1
                completed_keys.append(f"{plat}:{vid}")
                continue

            # Auto-cleanup after 72 hours past publish_at_utc
            if now - pub_dt >= timedelta(hours=72):
                stats["expired"] += 1
                completed_keys.append(f"{plat}:{vid}")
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
                    if not ENABLE_YOUTUBE_AUTO_COMMENT:
                        logger.info("YouTube auto-comment disabled (ENABLE_YOUTUBE_AUTO_COMMENT=False); skipping %s.", vid)
                        stats["skipped"] = stats.get("skipped", 0) + 1
                        continue
                    _post_youtube_comment(channel, vid, comment_text)
                elif plat == "facebook":
                    _post_facebook_comment(channel, vid, comment_text)
                else:
                    stats["removed"] += 1
                    continue
                stats["posted"] += 1
                completed_keys.append(f"{plat}:{vid}")
                if db_client:
                    try:
                        db_client.mark_video_commented(plat, vid)
                    except Exception:
                        pass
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
                    completed_keys.append(f"{plat}:{vid}")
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
                    completed_keys.append(f"{plat}:{vid}")
                    continue

                stats["retried"] += 1
                remaining.append(item)

        save_pending_comments(remaining, queue_path)
        _mark_catchup_done_and_prune(queue_path, completed_keys, now, retention_hours=72)
    return stats
