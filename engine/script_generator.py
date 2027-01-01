"""Gemini-powered script & metadata generator with >65% uniqueness & 5-part series funnel."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional

import requests
from google import genai
from google.genai import types

from engine.config import FORMAT_SPECS
from engine.db import DatabaseClient
from engine.history import HistoryManager

NICHE_DESCRIPTION = (
    "Lost Civilizations, Forbidden Archaeology, Unsolved Historical Artifacts, "
    "and Ancient Mysteries"
)

STYLE_RULES = (
    "VISUAL & POLICY RULES (STRICT): "
    "Every visual_prompt must describe a bright, high-contrast stylized cinematic digital illustration, "
    "ancient artwork, or dramatic silhouette with Dark Obsidian (#0B0C10) depth and glowing "
    "Antique Gold (#D4AF37) focal highlights (NEVER pure black empty darkness on frame 1). "
    "STRICTLY NO HUMANS / NO PORTRAITS: Always enforce 'strictly no humans, no people, no faces, "
    "no portraits, no women, no men, purely inanimate environment, architecture, artifacts, or cosmic scenery'. "
    "NEVER include real human faces, closeups of people, living animals, statues with faces, or photorealistic humans. "
    "Focus ONLY on monolithic ruins, subterranean chambers, glowing engraved stone tablets, "
    "antique clockwork gears, deep space cosmic scenery, sunken temples, and ancient artifacts."
)

MID_ROLL_CTAS: Dict[str, str] = {
    "en": "If uncovered artifacts like this fascinate you, subscribe now so you never miss the next declassified mystery.",
    "es": "Si estos hallazgos ocultos te intrigan, suscríbete ahora para no perderte la próxima investigación.",
    "de": "Wenn dich solche verbotenen Artefakte faszinieren, abonniere jetzt, um das nächste ungelöste Rätsel nicht zu verpassen.",
    "fr": "Si ces artefacts inexpliqués vous fascinent, abonnez-vous pour ne pas manquer la prochaine enquête secrète.",
    "pt": "Se estes artefatos ocultos intrigam você, inscreva-se agora para não perder o próximo mistério.",
    "ja": "こうした禁断の遺物と古代の謎に惹かれたなら、次回の未解決ファイルを見逃さないようチャンネル登録をお忘れなく。",
    "ko": "이처럼 감춰진 고대 유물의 미스터리가 흥미롭다면, 다음 비밀 다큐멘터리를 놓치지 않도록 지금 구독해 주세요.",
}

END_DOC_TEASERS: Dict[str, str] = {
    "en": "Coming in our next documentary: a sunken geometric structure buried beneath the ocean floor that rewrites human chronology.",
    "es": "En nuestro próximo documental: una estructura geométrica sumergida bajo el océano que desafía toda cronología conocida.",
    "de": "In unserer nächsten Dokumentation: eine versunkene geometrische Struktur auf dem Meeresgrund, die jede bekannte Zeitlinie infrage stellt.",
    "fr": "Dans notre prochain documentaire : une structure géométrique engloutie sous l'océan qui bouleverse la chronologie antique.",
    "pt": "Em nosso próximo documentário: uma estrutura geométrica submersa no oceano que desafia toda a cronologia antiga.",
    "ja": "次回のドキュメンタリーでは、海底深くに沈む謎の幾何学構造物が古代史の常識を根底から覆します。",
    "ko": "다음 다큐멘터리에서는 깊은 바다 아래 가라앉은 기하학적 고대 구조물이 인류의 연대기를 어떻게 뒤집는지 추적합니다.",
}

HOOK_ANGLES: List[str] = [
    "Angle A (Bold Fact + Exact Number/Age): Lead in the first 2 seconds with a specific impossible number, age, alloy, or weight (e.g., 2,500-year-old chrome, 160-ton monolith, 3,000 underground chambers).",
    "Angle B (Either/Or Curiosity Question): Open with a sharp either/or tech question challenging mainstream history (e.g., 'Sacred temple — or acoustic resonance chamber?').",
    "Angle C (Modern Engineering 'What-If' Comparison): Reframe the relic against modern tech or ask 'What if modern lathes/metallurgy...?' (proven top winner on JA/KO 1,100+ view Shorts).",
    "Angle D (Story Cliffhanger / Forbidden Anomaly): Open mid-discovery with a haunting, forbidden anomaly that leaves one impossible detail unresolved until the end (Part X/5 momentum).",
]

WINNING_PATTERN_DIRECTIVE = (
    "PROVEN RELIC WINNING PATTERNS (from live 7-channel audit — apply strictly):\n"
    "- Prioritize concrete ancient-tech angles: impossible metallurgy/nano-plating, acoustic/resonance temples, "
    "precision stone cutting, hydraulic/optical anomalies, vitrified forts, and sealed underground labyrinths.\n"
    "- STRICT B-ROLL ALIGNMENT: Every scene visual_prompt MUST depict archaeology, metallurgy, or ancient architecture "
    "directly tied to the narration (NEVER school bus, pumpkin, flowers, car, drone, code, or modern off-topic objects).\n"
    "- Keep Shorts pacing crisp with a fresh visual or meaningful motion cut every 2-4 seconds and ONE clean focal artifact.\n"
    "- Always frame the episode naturally as a serialized mystery (Part X/5 equivalent) WITHOUT duplicating the episode tag (never write '(2부) (2부/5부)')."
)

NATIVE_SPOKEN_HOOK_GUIDES: Dict[str, str] = {
    "en": "Use natural, tense spoken American/British documentary cadence (short punchy opening line, zero textbook stiffness).",
    "es": "Usa español hablado natural y atrapante (ritmo ágil y misterioso, NUNCA traducción literal del inglés ni saludos).",
    "de": "Nutze gesprochenes, packendes Doku-Deutsch (kurzer Paukenschlag-Einstieg, keine steife Übersetzung oder Begrüßung).",
    "fr": "Utilise un français parlé naturel et percutant (accroche immédiate et mystérieuse, jamais de traduction littérale ni bonjour).",
    "pt": "Use português falado natural e envolvente (abertura direta e intrigante, sem tradução literal do inglês nem saudações).",
    "ja": "英語の直訳ではなく、日本の視聴者が思わず手を止める自然な語り口調のフックで即座に本題へ入ること。",
    "ko": "영어 직역체가 아닌, 한국 시청자가 스크롤을 멈추고 몰입하는 자연스러운 구어체 미스터리 훅으로 바로 시작하세요.",
}

COMPLEMENTARY_THUMB_FALLBACKS: Dict[str, List[str]] = {
    "en": ["12,000 YEARS OLD?", "IMPOSSIBLE DESIGN", "BURIED SECRET", "FORBIDDEN RELIC"],
    "es": ["¿12.000 AÑOS?", "DISEÑO IMPOSIBLE", "SECRETO OCULTO", "RELIQUIA PROHIBIDA"],
    "de": ["UNMÖGLICHER FUND?", "12.000 JAHRE ALT", "GEHEIMES RELIKT", "VERBOTENE SPUR"],
    "fr": ["12 000 ANS ?", "ÉNIGME INTERDITE", "SECRET ENFOUI", "RELIQUE IMPOSSIBLE"],
    "pt": ["12.000 ANOS?", "ENIGMA PROIBIDO", "SEGREDO ENTERRADO", "RELÍQUIA IMPOSSÍVEL"],
    "ja": ["1万2千年前の謎", "説明不能の遺物", "封印された真実", "禁断のオーパーツ"],
    "ko": ["1만2천 년의 비밀", "불가능한 유물", "봉인된 진실", "금지된 고대 기술"],
}

_GENERIC_INTRO_RE = re.compile(
    r"^(?:"
    r"(?:welcome\s+back|hello\s+everyone|hey\s+guys|hi\s+everyone)[,!.\s-]*"
    r"|(?:today\s+we(?:'ll|\s+will|\s+are\s+going\s+to)?\s+(?:talk|explore|look|discover|dive)\s*(?:about|into|at)?\s*[,:;\-\s]*)"
    r"|(?:in\s+this\s+video(?:\s*,?\s*we(?:'ll|\s+will)?\s*(?:talk|explore|look|see)?\s*(?:about|at|into)?)?\s*[,:;\-\s]*)"
    r"|(?:let(?:'s|\s+us)\s+dive\s+(?:right\s+)?in(?:to)?[,.:!\-\s]*)"
    r"|(?:in\s+today(?:'s)?\s+episode[,.:!\-\s]*)"
    r"|(?:bienvenidos(?:\s+de\s+nuevo)?|hola\s+a\s+todos)[,!.\s-]*"
    r"|(?:hoy\s+vamos\s+a\s+(?:hablar|ver|explorar)\s*(?:sobre|de)?\s*[,:;\-\s]*|en\s+este\s+v[ií]deo[,:;\-\s]*)"
    r"|(?:willkommen(?:\s+zurück)?|hallo\s+zusammen)[,!.\s-]*"
    r"|(?:heute\s+sprechen\s+wir(?:\s+über)?\s*[,:;\-\s]*|in\s+diesem\s+video[,:;\-\s]*)"
    r"|(?:bienvenue|bonjour\s+[àa]\s+tous)[,!.\s-]*"
    r"|(?:aujourd'hui\s+nous\s+allons\s*(?:parler|voir|découvrir)?\s*(?:de)?\s*[,:;\-\s]*|dans\s+cette\s+vidéo[,:;\-\s]*)"
    r"|(?:bem-vindos(?:\s+de\s+volta)?|ol[áa]\s+a\s+todos)[,!.\s-]*"
    r"|(?:hoje\s+vamos\s+(?:falar|explorar)\s*(?:sobre|de)?\s*[,:;\-\s]*|neste\s+v[íi]deo[,:;\-\s]*)"
    r"|(?:皆さんこんにちは|こんにちは|今回は、?|今日の動画では、?)\s*"
    r"|(?:여러분\s*안녕하세요|안녕하세요|오늘은|이번\s*영상에서는)\s*"
    r")+",
    re.IGNORECASE,
)

LOCALIZED_VIRAL_HASHTAGS: Dict[str, List[str]] = {
    "en": [
        "#AncientMysteries", "#ForbiddenHistory", "#LostCivilizations", "#Archaeology", "#HiddenHistory",
        "#Megaliths", "#OutOfPlaceArtifacts", "#AncientEngineering", "#SunkenRuins", "#UnsolvedHistory",
        "#AncientSecrets", "#ForgottenRelics",
    ],
    "es": [
        "#MisteriosAntiguos", "#HistoriaOculta", "#CivilizacionesPerdidas", "#Arqueología", "#EnigmasAntiguos",
        "#ArqueologíaProhibida", "#Megalitos", "#RuinasAntiguas", "#ArtefactosImposibles", "#SecretosDelPasado",
        "#CiudadesSumergidas", "#CulturasPerdidas",
    ],
    "de": [
        "#AntikeRätsel", "#VerboteneGeschichte", "#VerloreneZivilisationen", "#Archäologie", "#GeheimeGeschichte",
        "#Megalithen", "#VergesseneKulturen", "#AntikeBauwerke", "#UnerklärlicheFunde", "#MysterienDerAntike",
        "#VersunkeneStädte", "#Geschichtsgeheimnisse",
    ],
    "fr": [
        "#MystèresAntiques", "#HistoireInterdite", "#CivilisationsPerdues", "#Archéologie", "#ÉnigmesAnciennes",
        "#ArchéologieInterdite", "#Mégalithes", "#CitésEnglouties", "#ArtefactsInexpliqués", "#HistoireSecrète",
        "#VestigesAntiques", "#TrésorsOubliés",
    ],
    "pt": [
        "#MistériosAntigos", "#HistóriaOculta", "#CivilizaçõesPerdidas", "#Arqueologia", "#EnigmasAntigos",
        "#ArqueologiaProibida", "#Megalitos", "#CidadesSubmersas", "#ArtefatosImpossíveis", "#SegredosDaHistória",
        "#RuínasAntigas", "#CulturasPerdidas",
    ],
    "ja": [
        "#古代ミステリー", "#オーパーツ", "#失われた文明", "#禁断の考古学", "#歴史の謎",
        "#古代遺跡", "#超古代文明", "#巨石文明", "#世界の謎", "#未解明ミステリー",
        "#遺跡探索", "#歴史ミステリー",
    ],
    "ko": [
        "#고대미스터리", "#오파츠", "#잃어버린문명", "#금지된고고학", "#역사미스터리",
        "#고대유적", "#초고대문명", "#거석유적", "#세계미스터리", "#미스터리다큐",
        "#유물발굴", "#숨겨진역사",
    ],
}

_PLATFORM_SPAM_HASHTAGS = {
    "shorts", "short", "youtubeshorts", "reels", "fbreels", "fyp", "foryou",
    "foryoupage", "viral", "trending", "explore",
}

_GENERIC_ENGLISH_NON_EN_HASHTAGS = {
    "ancientmysteries", "ancientmystery", "forbiddenhistory", "lostcivilizations",
    "lostcivilization", "archaeology", "archeology", "hiddenhistory", "history",
    "mystery", "mysteries", "ancient", "ancienthistory", "ancientsecrets",
    "unsolvedmysteries", "ancienttechnology", "megaliths", "artifacts", "relics",
}

LOCALIZED_SEO_KEYWORDS: Dict[str, List[str]] = {
    "en": [
        "ancient mysteries documentary", "lost civilizations history", "forbidden archaeology",
        "unsolved historical artifacts", "ancient technology explained", "megalithic ruins",
        "hidden history", "ancient engineering", "archaeological discoveries",
        "ancient secrets", "world history mysteries", "out of place artifacts",
        "ancient monuments", "unexplained ruins", "sunken cities",
        "forgotten civilizations", "ancient stone structures", "history mysteries",
        "archaeology mystery", "Relic Archive",
    ],
    "es": [
        "misterios antiguos", "civilizaciones perdidas", "arqueología prohibida",
        "artefactos imposibles", "historia oculta documental", "enigmas de la historia",
        "tecnología antigua perdida", "ruinas megalíticas", "descubrimientos arqueológicos",
        "secretos de la antigüedad", "documentales de historia", "objetos fuera de lugar",
        "culturas desaparecidas", "ciudades sumergidas", "historia antigua misterios",
        "megalitos inexplicables", "enigmas arqueológicos", "civilizaciones desaparecidas",
        "documental misterios del pasado", "Relic Archive Español",
    ],
    "de": [
        "antike rätsel", "verlorene zivilisationen", "verbotene archäologie",
        "ungelöste artefakte", "geheime geschichte doku", "unerklärliche phänomene",
        "antike hochkulturen", "megalithische bauwerke", "archäologische entdeckungen",
        "rätsel der menschheit", "untergegangene kulturen", "ooparts deutsch",
        "geschichtsdokumentation", "versunkene städte", "antike bauwerke geheimnisse",
        "mysterien der antike", "vergessene weltgeschichte", "archäologie doku",
        "geheimnisse der vergangenheit", "Relic Archive Deutsch",
    ],
    "fr": [
        "mystères antiques", "civilisations perdues", "archéologie interdite",
        "artefacts inexpliqués", "histoire secrète documentaire", "énigmes historiques",
        "technologies antiques oubliées", "vestiges mégalithiques", "découvertes archéologiques",
        "secrets de l'antiquité", "documentaire histoire ancienne", "objets impossibles",
        "anciens bâtisseurs", "cités englouties", "mystères du passé",
        "archéologie mystérieuse", "monuments mégalithiques", "civilisations disparues",
        "énigmes archéologiques", "Relic Archive Français",
    ],
    "pt": [
        "mistérios antigos", "civilizações perdidas", "arqueologia proibida",
        "artefatos impossíveis", "história oculta documentário", "enigmas da antiguidade",
        "tecnologia antiga perdida", "ruínas megalíticas", "descobertas arqueológicas",
        "segredos da história", "documentários históricos", "objetos fora do tempo",
        "povos desaparecidos", "cidades submersas", "mistérios da arqueologia",
        "monumentos antigos inexplicáveis", "história antiga oculta", "enigmas históricos",
        "civilizações esquecidas", "Relic Archive Português",
    ],
    "ja": [
        "古代ミステリー", "失われた文明", "禁断の考古学", "オーパーツ",
        "超古代文明", "歴史の謎 ドキュメンタリー", "古代テクノロジー",
        "遺跡の謎", "未解決の遺物", "考古学の発見", "古代建築の秘密",
        "世界の不思議", "古代史の闇", "海底遺跡の謎", "巨大石造建築",
        "消えた古代都市", "オーパーツ解説", "未解明の歴史",
        "古代の驚異", "Relic Archive 日本語",
    ],
    "ko": [
        "고대 미스터리", "잃어버린 문명", "금지된 고고학", "오파츠",
        "초고대 문명", "역사 다큐멘터리", "고대 공학의 비밀",
        "유적지 미스터리", "미스터리 유물", "고고학 발견", "사라진 문명",
        "고대 건축 비밀", "풀리지 않은 역사", "바다 속 유적",
        "거석 문명의 비밀", "고대 기술 미스터리", "역사 미스터리 쇼츠",
        "잊혀진 고대 도시", "미지의 고대 유물", "Relic Archive 한국어",
    ],
}


class ScriptGenerator:
    def __init__(
        self,
        db: DatabaseClient,
        history: Optional[HistoryManager] = None,
    ) -> None:
        self.db = db
        self.history = history or HistoryManager()
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set.")
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                api_version="v1beta",
                timeout=35000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        self.model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
        # Live-tested active Gemini Flash/Lite round-robin pool (dead 404 models removed)
        self.fallback_models = [
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-3-flash-preview",
            "gemini-flash-latest",
            "gemini-3.8-flash",
            "gemini-3.7-flash",
            "gemini-3.6-flash",
            "gemini-3.1-flash-lite-preview",
            "gemini-4-hydrogen",
            "gemini-4-neon",
            "gemini-4-carbon",
        ]
        self._daily_exhausted: set[str] = set()
        self._cooldown_until: Dict[str, float] = {}
        self._rr_index: int = 0
        self._rr_lock = threading.Lock()

    @staticmethod
    def _coerce_json_dict(parsed: Any) -> Dict[str, Any]:
        """Coerce Gemini JSON output into a dict (handling array-wrapped scenes or objects)."""
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            dict_items = [x for x in parsed if isinstance(x, dict)]
            if dict_items and any("narration" in x for x in dict_items):
                return {"scenes": dict_items}
            if len(dict_items) == 1:
                return dict_items[0]
        raise ValueError(f"Expected JSON object from Gemini, got {type(parsed).__name__}")

    @staticmethod
    def _extract_json_text(raw: str) -> Any:
        """Strip markdown fences or surrounding prose and parse JSON cleanly."""
        cleaned = re.sub(
            r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE | re.MULTILINE
        ).strip()
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            m = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", cleaned)
            if m:
                return json.loads(m.group(1))
            raise

    @staticmethod
    def _is_permanent_model_error(err_str: str) -> bool:
        """Detect daily quota exhaustion or missing model errors to skip without retrying."""
        lower = err_str.lower()
        if "404" in err_str or "not_found" in lower:
            return True
        if ("429" in err_str or "resource_exhausted" in lower) and any(
            k in lower for k in ("perday", "generaterequestsperday", "free_tier_requests")
        ):
            return True
        return False

    def _generate_json_cloudflare_fallback(self, prompt: str) -> Optional[Dict[str, Any]]:
        """Emergency Cloudflare Workers AI text LLM fallback when all Gemini models exhaust daily quota."""
        cf_account = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
        cf_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
        if not (cf_account and cf_token):
            return None
        url = f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/ai/run/@cf/meta/llama-3.3-70b-instruct-fp8-fast"
        headers = {
            "Authorization": f"Bearer {cf_token}",
            "Content-Type": "application/json",
        }
        payload = {
            "messages": [
                {
                    "role": "system",
                    "content": "Return ONLY a valid single JSON object matching the user's schema. No markdown fences or extra commentary.",
                },
                {"role": "user", "content": prompt},
            ],
            "max_tokens": 8192,
            "temperature": 0.8,
        }
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=90)
            if resp.status_code != 200:
                return None
            result = (resp.json() or {}).get("result") or {}
            raw = result.get("response")
            if isinstance(raw, (dict, list)):
                return self._coerce_json_dict(raw)
            if isinstance(raw, str) and raw.strip():
                return self._coerce_json_dict(self._extract_json_text(raw))
        except Exception:
            return None
        return None

    def _generate_json(self, prompt: str) -> Dict[str, Any]:
        last_err: Optional[Exception] = None
        if not hasattr(self, "_daily_exhausted"):
            self._daily_exhausted = set()
        if not hasattr(self, "_cooldown_until"):
            self._cooldown_until = {}
        if not hasattr(self, "_rr_index"):
            self._rr_index = 0
        if not hasattr(self, "_rr_lock"):
            self._rr_lock = threading.Lock()

        models_to_try = [self.model] + [m for m in self.fallback_models if m != self.model]

        for round_idx in range(2):
            now_ts = time.time()
            with self._rr_lock:
                start_idx = self._rr_index % len(models_to_try)
                rotated = models_to_try[start_idx:] + models_to_try[:start_idx]
                if round_idx == 0:
                    active_models = [
                        m for m in rotated
                        if m not in self._daily_exhausted and now_ts >= self._cooldown_until.get(m, 0.0)
                    ]
                    # If all models are on temporary cooldown, still try non-exhausted rotated models
                    if not active_models:
                        active_models = [m for m in rotated if m not in self._daily_exhausted]
                else:
                    active_models = [m for m in rotated if m not in self._daily_exhausted]

            if not active_models:
                break

            for model_name in active_models:
                try:
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.88,
                            max_output_tokens=16384,
                        ),
                    )
                    parsed = self._extract_json_text(resp.text or "")
                    result = self._coerce_json_dict(parsed)
                    with self._rr_lock:
                        self._cooldown_until.pop(model_name, None)
                        self._rr_index = (models_to_try.index(model_name) + 1) % len(models_to_try)
                    return result
                except Exception as exc:
                    last_err = exc
                    err_str = str(exc)
                    if self._is_permanent_model_error(err_str):
                        with self._rr_lock:
                            self._daily_exhausted.add(model_name)
                        continue
                    # Switch to next healthy model in 2s on 503/504/429 spikes + short 120s cooldown
                    if any(
                        k in err_str
                        for k in ("503", "504", "UNAVAILABLE", "DEADLINE_EXCEEDED", "429", "RESOURCE_EXHAUSTED")
                    ):
                        with self._rr_lock:
                            self._cooldown_until[model_name] = time.time() + 120.0
                        time.sleep(2)
            if round_idx < 1:
                with self._rr_lock:
                    has_active = any(m not in self._daily_exhausted for m in models_to_try)
                    self._rr_index = (self._rr_index + 1) % len(models_to_try)
                if has_active:
                    time.sleep(2)

        cf_out = self._generate_json_cloudflare_fallback(prompt)
        if cf_out is not None:
            return cf_out
        raise RuntimeError(f"Gemini generation failed across models: {last_err}")

    def pick_unique_topic(
        self,
        format_type: str,
        forced_topic: Optional[str] = None,
        series_context: Optional[str] = None,
    ) -> str:
        if forced_topic and forced_topic.strip():
            return forced_topic.strip()

        used = self.db.get_used_topics(limit=200)
        norm_used = {re.sub(r"[^a-z0-9]+", " ", t.lower()).strip() for t in used}
        forbidden_block = "\n".join(f"- {t}" for t in used[:120]) if used else "(none yet)"
        series_hint = (
            f"\nSeries theme context (pick a fresh distinct sub-mystery/artifact angle): {series_context}"
            if series_context
            else ""
        )

        prompt = f"""You are the Lead Historical Researcher for "Relic Archive".
Niche: {NICHE_DESCRIPTION}.
Format: {format_type}.{series_hint}

Pick ONE specific, hyper-intriguing, lesser-known or deeply mysterious archaeological artifact,
lost civilization, or forbidden history discovery that has NOT been covered yet.

FORBIDDEN TOPICS (never repeat or closely paraphrase these):
{forbidden_block}

Return JSON only:
{{
  "topic": "Short, clear English master topic title (5-10 words)",
  "angle": "One sentence explaining the core curiosity-gap mystery"
}}"""
        candidate = "Unexplained Megalithic Chambers of Ancient Times"
        for _ in range(4):
            data = self._generate_json(prompt)
            candidate = str(data["topic"]).strip()
            norm_cand = re.sub(r"[^a-z0-9]+", " ", candidate.lower()).strip()
            is_hist_unique, _ = self.history.is_topic_unique(candidate)
            if norm_cand and norm_cand not in norm_used and is_hist_unique:
                return candidate
        return candidate

    def generate_localized_script(
        self,
        master_topic: str,
        channel: Dict[str, Any],
        format_type: str,
        slot_type: str = "short_1",
        episode_num: int = 1,
        linked_long_video: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        spec = FORMAT_SPECS[format_type]
        if format_type in {"medium", "deep_dive"}:
            return self._generate_longform_script(master_topic, channel, spec)

        lang = channel["language"]
        lang_name = channel["language_name"]
        brand_name = channel["brand_name"]
        target_country = channel["target_country"]
        series_badge = channel.get("series_badge_template", "Part {ep}/5").format(ep=episode_num)

        if slot_type == "short_3" and linked_long_video:
            long_title = linked_long_video.get("title", master_topic)
            funnel_rules = f"""SHORT #3 LONG-VIDEO FUNNEL RULES:
- This Short is an UNSOLVED CLIFFHANGER TEASER tied directly to today's full investigation: "{long_title}" (Topic: "{master_topic}").
- FIRST 1.5-3 SECONDS PATTERN INTERRUPT: Reveal the most shocking contradiction or impossible fact IMMEDIATELY (STRICTLY ZERO greetings like "Welcome back", "Today we will talk about", or "In this video").
- Build unbearable suspense across 10-12 fast scenes (2.5-3.5s each), and end with a crisp 2-second cliffhanger directing viewers to the full investigation linked below.
- NEVER say generic "like and subscribe"."""
        else:
            next_ep = (episode_num % 5) + 1
            funnel_rules = f"""5-PART MINI-SERIES & CONVERSION RULES:
- Episode label: "{series_badge}" (include this exact episode tag cleanly in the title).
- FIRST 1.5-3 SECONDS PATTERN INTERRUPT: Open IMMEDIATELY with a high-tension Curiosity Gap, astonishing number, or provocative question. STRICTLY BAN generic intros ("Welcome back", "Today we will talk about", "In this video", "Let's dive in", or local equivalents).
- VISUAL PACING: Write 14-18 concise scenes so visuals cut every 2-4 seconds (never repeat the same shot). Scene 1's visual_prompt MUST depict ONE single dominant, uncluttered ancient relic or monument with dramatic lighting (clean Shorts cover).
- FINAL 3-5 SECONDS VIRAL CLOSER & CTA: End the final scene with an unanswered high-curiosity twist teasing Part {next_ep}/5 + a natural, non-spammy CTA (e.g., asking viewers what they think caused the anomaly and inviting them to catch Part {next_ep}/5 before it vanishes from the feed), bridging smoothly back toward Scene 1.
- STRICTLY BAN generic phrases like "like and subscribe", "smash the like button", or "follow for more"."""

        length_guidance = (
            f"195 to 235 Japanese characters TOTAL across {spec.min_scenes}-{spec.max_scenes} scenes (strictly 45-70 seconds spoken)"
            if lang == "ja"
            else (
                f"75 to 95 Korean words (190 to 235 Hangul chars) TOTAL across {spec.min_scenes}-{spec.max_scenes} scenes (strictly 45-70 seconds spoken)"
                if lang == "ko"
                else f"100 to 125 spoken words TOTAL across {spec.min_scenes}-{spec.max_scenes} scenes (strictly 45-70 seconds spoken)"
            )
        )

        native_hook_guide = NATIVE_SPOKEN_HOOK_GUIDES.get(lang, NATIVE_SPOKEN_HOOK_GUIDES["en"])
        recent_titles = self.history.get_recent_titles(lang, limit=6)
        hook_angle = HOOK_ANGLES[len(recent_titles) % len(HOOK_ANGLES)]
        recent_block = (
            "\nRECENT TITLES ON THIS CHANNEL (DO NOT reuse their opening verbs, adjectives, or phrasing):\n"
            + "\n".join(f"- {t}" for t in recent_titles)
            if recent_titles
            else ""
        )

        extra_avoid = ""
        for attempt in range(3):
            prompt = f"""You are the Head Scriptwriter for "{brand_name}" ({lang_name}, target audience: {target_country}).
Niche: {NICHE_DESCRIPTION}.
Master Topic: "{master_topic}"
Format: short ({length_guidance}).
REQUIRED HOOK ANGLE: {hook_angle}
NATIVE SPOKEN HOOK STYLE: {native_hook_guide}
{WINNING_PATTERN_DIRECTIVE}{recent_block}
{funnel_rules}
{extra_avoid}

LANGUAGE & HASHTAG RULES:
1. Write ALL narration, title, description, hashtags, tags, and thumbnail_text natively in {lang_name} ({lang}) — idiomatic, spoken storytelling (NEVER stiff literal translation from English).
2. STRICT DURATION CAP: Keep each scene narration crisp (1 short punchy sentence) so total spoken audio stays naturally 45-70 seconds (NEVER under 40s or over 80s!).
3. TITLE RULE: Clean curiosity-gap title under 70 characters (including '{series_badge}'); NEVER put any URL or link in the title.
4. FAST OPENING & SEAMLESS LOOP ENDING: Scene 1 MUST hit in 1.5-3.0 seconds with zero preamble (1.8s-2.5s per early scene). Close the final scene with a smooth loop-back connector to Scene 1 OR a sharp mystery question that triggers re-watches & comments (NO spammy bait).
5. REGIONAL LOCAL-LANGUAGE SEO (CRITICAL): Generate 5 FRESH, topic-specific hashtags AND 15-20 SEO keywords in "tags" tailored strictly to "{master_topic}" in {lang_name} ({lang}) for viewers in {target_country}. For non-English channels, aside from optional #RelicArchive, ALL hashtags and tags MUST be strictly in {lang_name} native script/language — NEVER English SEO terms!
6. Keep "visual_prompt" in English, matching the exact relic/site of "{master_topic}". Scene 1 MUST feature ONE clean, dominant focal artifact/structure with dramatic rim light (no cluttered small objects).
7. Include an optional short "fact_badge" (2-3 words max in {lang_name}, e.g. "12,000 YEARS", "100 TONS") on scenes with striking numbers/dates/places.
8. {STYLE_RULES}
9. "thumbnail_text" (on-screen cover hook): MUST be 2-4 punchy complementary words in {lang_name} that NEVER copy the title verbatim — add a fresh shock/number/question angle!

Return valid JSON only:
{{
  "title": "High-CTR curiosity-gap localized title including '{series_badge}' (max 70 chars, no URLs)",
  "thumbnail_text": "2-4 word high-CTR hook",
  "description": "Engaging 2-paragraph localized description + 5 topic-specific hashtags",
  "hashtags": ["#TopicTag1", "#TopicTag2", "#TopicTag3", "#TopicTag4", "#TopicTag5"],
  "tags": ["15 to 20 localized native search keywords in {lang_name}"],
  "first_comment": "One unique, thoughtful, respectful discussion question in {lang_name} tailored strictly to a specific clue in {master_topic} (NEVER generic template, ZERO URLs, max 180 chars)",
  "sfx_mood": "space | wind | ocean | rain",
  "scenes": [
    {{
      "narration": "Spoken narration for this scene in {lang_name}",
      "fact_badge": "2-3 word number/date callout (or empty)",
      "visual_prompt": "Bright high-contrast stylized dark cinematic digital illustration..."
    }}
  ]
}}"""
            data = self._generate_json(prompt)
            payload = self._normalize_script_payload(
                data, channel, spec, series_badge=series_badge
            )
            spoken_units = self._estimate_spoken_words(payload["scenes"], lang)
            if spoken_units > spec.max_words:
                extra_avoid = (
                    f"\nPREVIOUS DRAFT WAS TOO LONG ({spoken_units} words > {spec.max_words}). "
                    f"Shorten every scene narration to 5-8 words so total fits {length_guidance}."
                )
                continue
            ok, reason = self.history.check_content_uniqueness(
                language=lang,
                title=payload["title"],
                description=payload["description"],
                hashtags=payload["hashtags"],
                scenes=payload["scenes"],
            )
            if ok:
                return payload
            extra_avoid = f"\nPREVIOUS ATTEMPT REJECTED ({reason}) — write completely different angle, title, description, and hashtags! (Attempt {attempt + 2})"
        return payload

    @staticmethod
    def _estimate_spoken_words(scenes: List[Dict[str, str]], language: str) -> int:
        """Estimate spoken word-equivalents for both spaced (Latin/KO) and non-spaced (JA) scripts."""
        total = 0
        for sc in scenes:
            txt = (sc.get("narration") or "").strip()
            if not txt:
                continue
            if language == "ja":
                total += max(1, int(round(len(re.sub(r"\s+", "", txt)) / 2.4)))
            elif language == "ko":
                total += max(1, int(round(len(txt.split()) * 1.25)))
            else:
                total += len(txt.split())
        return total

    def _generate_longform_script(
        self,
        master_topic: str,
        channel: Dict[str, Any],
        spec: Any,
    ) -> Dict[str, Any]:
        """
        Generate 8-12m (medium) or 30-40m (deep_dive) scripts via multi-chapter calls
        with re-hooks every 4-5 minutes and automatic expansion until min_words is met.
        """
        lang = channel["language"]
        lang_name = channel["language_name"]
        brand_name = channel["brand_name"]
        num_chapters = 2 if spec.name == "medium" else 4
        target_min_label = "10-minute" if spec.name == "medium" else "35-minute"

        native_hook_guide = NATIVE_SPOKEN_HOOK_GUIDES.get(lang, NATIVE_SPOKEN_HOOK_GUIDES["en"])
        recent_titles = self.history.get_recent_titles(lang, limit=6)
        hook_angle = HOOK_ANGLES[len(recent_titles) % len(HOOK_ANGLES)]
        recent_block = (
            "\nRECENT TITLES ON THIS CHANNEL (DO NOT repeat their opening verbs or phrasing):\n"
            + "\n".join(f"- {t}" for t in recent_titles)
            if recent_titles
            else ""
        )

        outline_prompt = f"""You are the Executive Producer of "{brand_name}" ({lang_name}).
Master Topic: "{master_topic}"
Niche: {NICHE_DESCRIPTION}.
REQUIRED HOOK ANGLE: {hook_angle}
NATIVE SPOKEN HOOK STYLE: {native_hook_guide}
{WINNING_PATTERN_DIRECTIVE}{recent_block}

Create a {num_chapters}-chapter documentary outline for a {target_min_label} archaeological mystery film.
For a 30-40 minute film, plant escalating narrative twists and curiosity re-hooks every ~4-5 minutes.
CRITICAL RULES:
- Title MUST be a high-CTR curiosity-gap title in {lang_name} strictly under 70 characters, with NO URLs or links.
- "thumbnail_text" MUST be 2 to 4 bold, high-contrast words in {lang_name} that COMPLEMENT the title (NEVER copy or repeat the title verbatim; highlight a shocking scale, age, contradiction, or secret question!).
- "thumbnail_prompt" MUST describe ONE dominant single focal relic/monument with dramatic rim lighting and clean dark negative space (NO cluttered multiple small objects, NO humans/faces).
- NEVER include video chapters or timestamps (like 00:00) in the description so documentary suspense stays intact.
- Generate 5 fresh topic-specific hashtags AND 15-20 SEO search keywords ("tags") strictly in {lang_name} ({lang}) native script/language for local viewers in {channel['target_country']} (for non-English channels, aside from optional #RelicArchive, NEVER output English hashtags or English tags).
Return JSON only:
{{
  "title": "High-CTR curiosity-gap documentary title in {lang_name} (max 70 chars, zero URLs)",
  "thumbnail_text": "2-4 punchy complementary words in {lang_name} (DO NOT repeat title)",
  "thumbnail_prompt": "One dramatic single focal ancient artifact or monolith of {master_topic}, bold rim lighting, clean dark negative space for text, high contrast, strictly no humans, no people, no faces, no portraits",
  "description": "Detailed 2-paragraph documentary description in {lang_name} with 5 topic-specific hashtags (NO timestamps or video chapters)",
  "hashtags": ["#Tag1", "#Tag2", "#Tag3", "#Tag4", "#Tag5"],
  "tags": ["15 to 20 localized native search keywords in {lang_name}"],
  "first_comment": "One unique, thoughtful, respectful discussion question in {lang_name} tailored strictly to a specific mystery inside {master_topic} (NEVER generic template, ZERO URLs, max 180 chars)",
  "sfx_mood": "space",
  "chapters": [
    {{"chapter_title": "Chapter 1 title", "focus": "What this chapter reveals"}}
  ]
}}"""
        outline = self._generate_json(outline_prompt)
        chapters = outline.get("chapters", [])[:num_chapters]
        while len(chapters) < num_chapters:
            idx_n = len(chapters) + 1
            chapters.append(
                {"chapter_title": f"Part {idx_n}", "focus": f"Deeper mystery of {master_topic}"}
            )

        all_scenes: List[Dict[str, str]] = []
        scenes_per_chapter = max(8, spec.min_scenes // num_chapters)
        words_per_chapter = max(380, spec.target_duration * 2 // num_chapters)

        def _append_chapter(ch_idx: int, ch_title: str, ch_focus: str, is_extra: bool = False) -> None:
            mid_ch_idx = 1 if num_chapters >= 2 else 0
            if ch_idx == 0:
                hook_note = (
                    "FIRST 1.5-3 SECONDS PATTERN INTERRUPT: ZERO welcome, ZERO greetings ('Welcome back', "
                    "'Today we will talk about', 'In this video', or local equivalents), ZERO slow background intro. "
                    f"{native_hook_guide} Open immediately on Frame 1 with the most mysterious fact, paradox, "
                    "or shocking archaeological contradiction."
                )
            elif is_extra:
                prev_tail = all_scenes[-1]["narration"][-140:] if all_scenes else master_topic
                hook_note = (
                    f'Continue seamlessly after: "...{prev_tail}" — introduce a new narrative twist, '
                    "forensic scan anomaly, or comparative ancient site without repeating earlier facts."
                )
            elif ch_idx == mid_ch_idx:
                hook_note = (
                    "Open with a fresh 4-5 minute re-hook twist, and naturally weave ONE story-aligned "
                    f"subscribe/follow invitation line in {lang_name} around the 35-40% mark of the documentary."
                )
            else:
                hook_note = (
                    "Open this chapter with a fresh 4-5 minute re-hook twist that deepens the mystery "
                    "and makes leaving impossible."
                )
            if ch_idx == num_chapters - 1 and not is_extra:
                hook_note += (
                    f" END OF DOCUMENTARY: On the final scene, include a 1-line teaser in {lang_name} "
                    "hinting at the next mystery documentary."
                )

            ch_prompt = f"""Write Chapter {ch_idx + 1} for "{brand_name}" in {lang_name} ({lang}).
Topic: "{master_topic}"
Chapter: "{ch_title}" — {ch_focus}
Target length: at least {words_per_chapter} spoken words (rich, detailed documentary storytelling) split across {scenes_per_chapter} scenes.
{hook_note}
{STYLE_RULES}

Return JSON only:
{{
  "scenes": [
    {{
      "narration": "Detailed, atmospheric documentary narration in {lang_name}",
      "visual_prompt": "Bright high-contrast stylized dark cinematic digital illustration..."
    }}
  ]
}}"""
            ch_data = self._generate_json(ch_prompt)
            scenes_list = ch_data if isinstance(ch_data, list) else ch_data.get("scenes", [])
            for sc in scenes_list:
                if isinstance(sc, dict) and sc.get("narration") and sc.get("visual_prompt"):
                    all_scenes.append(
                        {
                            "narration": str(sc["narration"]).strip(),
                            "visual_prompt": str(sc["visual_prompt"]).strip(),
                            "fact_badge": str(sc.get("fact_badge", "")).strip(),
                        }
                    )

        for idx, ch in enumerate(chapters):
            _append_chapter(
                idx,
                str(ch.get("chapter_title", f"Part {idx + 1}")),
                str(ch.get("focus", master_topic)),
            )

        max_extra = 3 if spec.name == "medium" else 4
        extra_i = 0
        while self._estimate_spoken_words(all_scenes, lang) < spec.min_words and extra_i < max_extra:
            _append_chapter(
                len(chapters) + extra_i,
                f"Hidden Evidence & Unanswered Anomalies ({extra_i + 1})",
                f"Further unexplored archaeological evidence and structural paradoxes of {master_topic}",
                is_extra=True,
            )
            extra_i += 1

        self._ensure_longform_midroll_and_teaser(all_scenes, lang)

        payload = {
            "title": outline.get("title", master_topic),
            "thumbnail_text": outline.get("thumbnail_text", "HIDDEN RELIC"),
            "thumbnail_prompt": outline.get("thumbnail_prompt", master_topic),
            "description": outline.get("description", channel["channel_description"]),
            "hashtags": outline.get("hashtags", []),
            "tags": outline.get("tags", channel["youtube_keywords"]),
            "first_comment": outline.get("first_comment", ""),
            "sfx_mood": outline.get("sfx_mood", "space"),
            "scenes": all_scenes,
        }
        return self._normalize_script_payload(payload, channel, spec)

    @staticmethod
    def _ensure_longform_midroll_and_teaser(scenes: List[Dict[str, str]], language: str) -> None:
        """Guarantee ~38% natural mid-roll CTA and final-scene next-doc teaser in native language."""
        if len(scenes) < 4:
            return
        mid_idx = max(1, min(len(scenes) - 2, int(round(len(scenes) * 0.38))))
        mid_txt = scenes[mid_idx]["narration"]
        cta_markers = ("subscribe", "subscr", "abonn", "abon", "inscrev", "チャンネル", "구독", "follow", "sigue", "folge", "suivez")
        if not any(m in mid_txt.lower() for m in cta_markers):
            cta_line = MID_ROLL_CTAS.get(language, MID_ROLL_CTAS["en"])
            scenes[mid_idx]["narration"] = f"{mid_txt} {cta_line}".strip()

        end_txt = scenes[-1]["narration"]
        teaser_markers = ("next", "próxim", "nächst", "prochain", "次回", "다음", "coming")
        if not any(m in end_txt.lower() for m in teaser_markers):
            teaser_line = END_DOC_TEASERS.get(language, END_DOC_TEASERS["en"])
            scenes[-1]["narration"] = f"{end_txt} {teaser_line}".strip()

    @staticmethod
    def _sanitize_clean_title(
        raw_title: str,
        series_badge: Optional[str] = None,
        max_chars: int = 70,
    ) -> str:
        """Strip any URLs and enforce clean <= 70 character curiosity-gap title."""
        cleaned = re.sub(r"https?://\S+|www\.\S+", "", raw_title or "", flags=re.IGNORECASE)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -|:")
        if not cleaned:
            cleaned = "Ancient Mystery"
        if series_badge and series_badge.lower() not in cleaned.lower():
            # Strip trailing duplicate short episode label like "(2부)" or "Part 2" before appending full badge
            cleaned = re.sub(
                r"\s*[\(\[]?(?:Part|Parte|Partie|Teil)\s*\d+|\d+부|第\d+話[\)\]]?\s*$",
                "",
                cleaned,
                flags=re.IGNORECASE,
            ).strip(" -|:,")
            badge_suffix = f" ({series_badge})"
            head_limit = max(20, max_chars - len(badge_suffix))
            if len(cleaned) > head_limit:
                cleaned = cleaned[:head_limit].rsplit(" ", 1)[0].strip(" ,.-:") or cleaned[:head_limit]
            cleaned = f"{cleaned}{badge_suffix}"
        if len(cleaned) > max_chars:
            cleaned = cleaned[:max_chars].rsplit(" ", 1)[0].strip(" ,.-:") or cleaned[:max_chars]
        return cleaned

    @staticmethod
    def _strip_chapters_timestamps(desc: str) -> str:
        """Remove any accidental chapter timestamp lines (e.g. 00:00 Intro) to keep suspense."""
        kept_lines = []
        for line in (desc or "").splitlines():
            if re.match(r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}\b", line):
                continue
            kept_lines.append(line)
        return re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).strip()

    @staticmethod
    def _strip_generic_intro(narration: str) -> str:
        """Remove generic greeting/intro boilerplate from opening narration if an LLM emits one."""
        txt = (narration or "").strip()
        if not txt:
            return txt
        stripped = _GENERIC_INTRO_RE.sub("", txt).strip()
        # Preserve original only if stripping would empty out short valid text
        if len(stripped) >= 12 or (any(ord(c) > 127 for c in stripped) and len(stripped) >= 5):
            return stripped[0].upper() + stripped[1:] if stripped and stripped[0].islower() else stripped
        return txt

    @staticmethod
    def _ensure_complementary_thumbnail_text(
        raw_thumb: str,
        clean_title: str,
        language: str,
        scenes: List[Dict[str, str]],
    ) -> str:
        """Enforce crisp 2-4 word complementary thumbnail hook that never copies the title verbatim."""
        candidate = re.sub(r"\s{2,}", " ", (raw_thumb or "").strip())
        words = candidate.split()
        if len(words) > 4:
            candidate = " ".join(words[:4])

        # Check overlap against clean_title (without series badge)
        title_core = re.sub(r"\([^)]*\)", "", clean_title or "").strip().lower()
        cand_lower = candidate.lower()
        title_words = {w for w in re.findall(r"\w+", title_core) if len(w) > 2}
        cand_words = {w for w in re.findall(r"\w+", cand_lower) if len(w) > 2}
        is_copy = bool(
            candidate
            and title_core
            and (
                cand_lower == title_core
                or (len(cand_words) >= 2 and len(cand_words & title_words) / max(1, len(cand_words)) >= 0.75)
            )
        )
        if not candidate or is_copy:
            # Prefer a punchy fact_badge from early scenes if available
            for sc in scenes[:4]:
                fb = str(sc.get("fact_badge", "")).strip()
                if fb and fb.lower() not in title_core and len(fb.split()) <= 4:
                    return fb[:36]
            choices = COMPLEMENTARY_THUMB_FALLBACKS.get(language, COMPLEMENTARY_THUMB_FALLBACKS["en"])
            idx = sum(ord(ch) for ch in (clean_title or "relic")) % len(choices)
            return choices[idx]
        return candidate[:36]

    @staticmethod
    def _normalize_localized_hashtags(
        raw_list: Any,
        description: str,
        language: str,
        title: str,
        target_count: int = 5,
    ) -> List[str]:
        """Keep strictly clean, single-token, native-language niche hashtags (4-5 tags, no spam/English leakage)."""
        candidates: List[str] = []
        for item in (raw_list or []):
            token = re.sub(r"[^\w]", "", str(item or "").strip().lstrip("#"), flags=re.UNICODE)
            if token:
                candidates.append(f"#{token}")
        if not candidates:
            for found in re.findall(r"#([^\s#]+)", str(description or "")):
                token = re.sub(r"[^\w]", "", found, flags=re.UNICODE)
                if token:
                    candidates.append(f"#{token}")

        cleaned: List[str] = []
        seen: set[str] = set()
        for tag in candidates:
            body = tag[1:]
            lower_body = body.lower()
            if not body or lower_body in _PLATFORM_SPAM_HASHTAGS:
                continue
            if language != "en":
                if lower_body in _GENERIC_ENGLISH_NON_EN_HASHTAGS:
                    continue
                if language in {"ja", "ko"} and not any(ord(ch) > 127 for ch in body):
                    continue
            if lower_body not in seen:
                cleaned.append(tag)
                seen.add(lower_body)

        pool = LOCALIZED_VIRAL_HASHTAGS.get(language, LOCALIZED_VIRAL_HASHTAGS["en"])
        offset = sum(ord(ch) for ch in (title or language)) % len(pool)
        rotated_pool = pool[offset:] + pool[:offset]
        for fallback_tag in rotated_pool:
            if len(cleaned) >= target_count:
                break
            fb_lower = fallback_tag[1:].lower()
            if fb_lower not in seen:
                cleaned.append(fallback_tag)
                seen.add(fb_lower)
        return cleaned[:target_count]

    def _normalize_script_payload(
        self,
        data: Dict[str, Any],
        channel: Dict[str, Any],
        spec: Any,
        series_badge: Optional[str] = None,
    ) -> Dict[str, Any]:
        scenes = [
            {
                "narration": str(s.get("narration", "")).strip(),
                "visual_prompt": str(s.get("visual_prompt", "")).strip(),
                "fact_badge": str(s.get("fact_badge", "")).strip(),
            }
            for s in data.get("scenes", [])
            if str(s.get("narration", "")).strip()
        ]
        if scenes:
            scenes[0]["narration"] = self._strip_generic_intro(scenes[0]["narration"])
        raw_title = self._sanitize_clean_title(
            str(data.get("title", "Ancient Mystery")).strip(),
            series_badge=series_badge,
            max_chars=70,
        )

        lang = channel["language"]
        raw_hashtags = self._normalize_localized_hashtags(
            data.get("hashtags"),
            str(data.get("description", "")),
            lang,
            raw_title,
            target_count=5,
        )

        desc = self._strip_chapters_timestamps(
            str(data.get("description", channel.get("channel_description", ""))).strip()
        )
        # Strip any leftover raw hashtag line at the end so only clean localized hashtags remain
        desc_no_tags = re.sub(r"(?:\s*#[^\s#]+)+", "", desc).strip()
        desc = f"{desc_no_tags}\n\n{' '.join(raw_hashtags)}".strip() if desc_no_tags else " ".join(raw_hashtags)

        thumb_text = self._ensure_complementary_thumbnail_text(
            str(data.get("thumbnail_text", "")),
            raw_title,
            lang,
            scenes,
        )
        raw_tags = [str(t).strip() for t in (data.get("tags") or []) if str(t).strip()]
        # For ja/ko, drop any stray purely-English SEO tags (except brand names) so native discovery stays 100% local
        if lang in {"ja", "ko"}:
            native_only = [
                t for t in raw_tags
                if any(ord(ch) > 127 for ch in t) or "relic" in t.lower()
            ]
            if native_only:
                raw_tags = native_only

        merged_tags = list(
            dict.fromkeys(
                raw_tags
                + list(channel.get("youtube_keywords", []))
                + LOCALIZED_SEO_KEYWORDS.get(lang, LOCALIZED_SEO_KEYWORDS["en"])
            )
        )
        raw_first_comment = re.sub(
            r"https?://\S+|www\.\S+", "", str(data.get("first_comment", "")).strip()
        ).strip()
        raw_first_comment = re.sub(r"\s{2,}", " ", raw_first_comment)[:260]

        return {
            "language": lang,
            "title": raw_title,
            "series_badge": series_badge or "",
            "thumbnail_text": (thumb_text or "LOST RELIC")[:36],
            "thumbnail_prompt": str(data.get("thumbnail_prompt", "")).strip(),
            "description": desc,
            "hashtags": raw_hashtags[:5],
            "tags": merged_tags[:20],
            "first_comment": raw_first_comment,
            "sfx_mood": str(data.get("sfx_mood", "space")).strip().lower(),
            "scenes": scenes,
            "target_format": spec.name,
        }
