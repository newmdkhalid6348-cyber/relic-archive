"""Gemini-powered script & metadata generator tailored for Relic Archive."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types

from engine.config import FORMAT_SPECS
from engine.db import DatabaseClient

NICHE_DESCRIPTION = (
    "Ancient History, Lost Civilizations, Archaeological Mysteries, "
    "Forbidden History, Hidden Artifacts, and Unexplained Ancient Engineering"
)

STYLE_RULES = (
    "VISUAL & POLICY RULES (STRICT): "
    "Every visual_prompt must describe a stylized dark cinematic digital illustration, "
    "ancient artwork, or dramatic silhouette with Dark Obsidian (#0B0C10) shadows and "
    "Antique Gold (#D4AF37) rim lighting. "
    "NEVER include real human faces, closeups of people, living animals, or photorealistic humans. "
    "Focus on monolithic ruins, subterranean chambers, glowing engraved stone tablets, "
    "forgotten brass/gold mechanisms, sunken temples, and cosmic star maps."
)


class ScriptGenerator:
    def __init__(self, db: DatabaseClient) -> None:
        self.db = db
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set.")
        self.client = genai.Client(api_key=api_key)
        self.model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
        self.fallback_models = ["gemini-3.5-flash-lite", "gemini-flash-latest"]

    def _generate_json(self, prompt: str) -> Dict[str, Any]:
        last_err: Optional[Exception] = None
        for model_name in [self.model] + [m for m in self.fallback_models if m != self.model]:
            try:
                resp = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.85,
                        max_output_tokens=8192,
                    ),
                )
                raw = (resp.text or "").strip()
                raw = re.sub(r"^```json\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
                return json.loads(raw)
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"Gemini generation failed across models: {last_err}")

    def pick_unique_topic(
        self, format_type: str, forced_topic: Optional[str] = None
    ) -> str:
        if forced_topic and forced_topic.strip():
            return forced_topic.strip()

        used = self.db.get_used_topics(limit=200)
        norm_used = {
            re.sub(r"[^a-z0-9]+", " ", t.lower()).strip() for t in used
        }
        forbidden_block = (
            "\n".join(f"- {t}" for t in used[:120])
            if used
            else "(none yet)"
        )
        prompt = f"""You are the Lead Historical Researcher for "Relic Archive".
Niche: {NICHE_DESCRIPTION}.
Format: {format_type}.

Pick ONE specific, hyper-intriguing, lesser-known or deeply mysterious archaeological topic,
lost civilization, or unexplained ancient engineering artifact that has NOT been covered yet.

FORBIDDEN TOPICS (never repeat or closely paraphrase these):
{forbidden_block}

Return JSON only:
{{
  "topic": "Short, clear English master topic title (5-10 words)",
  "angle": "One sentence explaining the core curiosity-gap mystery"
}}"""
        for _ in range(3):
            data = self._generate_json(prompt)
            candidate = str(data["topic"]).strip()
            norm_cand = re.sub(r"[^a-z0-9]+", " ", candidate.lower()).strip()
            if norm_cand and norm_cand not in norm_used:
                return candidate
        return candidate

    def generate_localized_script(
        self,
        master_topic: str,
        channel: Dict[str, Any],
        format_type: str,
    ) -> Dict[str, Any]:
        spec = FORMAT_SPECS[format_type]
        lang = channel["language"]
        lang_name = channel["language_name"]
        brand_name = channel["brand_name"]
        target_country = channel["target_country"]

        if format_type in {"medium", "deep_dive"}:
            return self._generate_longform_script(master_topic, channel, spec)

        prompt = f"""You are the Head Scriptwriter for "{brand_name}" ({lang_name}, target audience: {target_country}).
Niche: {NICHE_DESCRIPTION}.
Master Topic: "{master_topic}"
Format: {format_type} ({spec.min_words} to {spec.max_words} spoken words, {spec.min_scenes} to {spec.max_scenes} scenes).

RETENTION & VIRAL HOOK RULES (CRITICAL):
1. SCROLL-STOPPER (FIRST 2-3 SECONDS / SCENE 1): Start immediately with a shocking archaeological contradiction, impossible date, or suppressed discovery in 8-14 punchy words that makes scrolling away impossible. NEVER use slow intros like "Welcome", "In this video", or "Have you ever wondered".
2. CURIOSITY-GAP & OPEN LOOPS (RETENTION): Expand the suspense over the first 5-8 seconds, and every 2-3 scenes drop a fresh escalating twist or unanswered question ("But beneath the seal lay something impossible...") so viewers stay hooked all the way to the end.
3. RE-WATCH LOOP (FOR SHORTS): If format is "short", end on a chilling revelation whose final cadence flows naturally back into Scene 1 to trigger re-watches.
4. Documentary tone: authoritative, mysterious, atmospheric, zero fluff.
5. Write ALL narration, title, description, hashtags, tags, and thumbnail_text natively in {lang_name} ({lang}) — natural idiom, not robotic translation.
6. Keep "visual_prompt" in English for image generation.
7. {STYLE_RULES}
8. "thumbnail_text" MUST be 2-3 high-CTR punchy words in {lang_name} (uppercase if Latin).

Return valid JSON only:
{{
  "title": "High-CTR localized title (max 75 chars)",
  "thumbnail_text": "2-3 word high-CTR hook",
  "description": "Engaging 2-paragraph localized description + 5 relevant hashtags",
  "tags": ["tag1", "tag2", "tag3", "tag4", "tag5", "tag6", "tag7"],
  "sfx_mood": "space | wind | ocean | rain",
  "scenes": [
    {{
      "narration": "Spoken narration for this scene in {lang_name}",
      "visual_prompt": "Stylized dark cinematic digital illustration..."
    }}
  ]
}}"""
        data = self._generate_json(prompt)
        return self._normalize_script_payload(data, channel, spec)

    @staticmethod
    def _estimate_spoken_words(scenes: List[Dict[str, str]], language: str) -> int:
        """Estimate spoken word-equivalents for both spaced (Latin/KO) and non-spaced (JA) scripts."""
        total = 0
        for sc in scenes:
            txt = (sc.get("narration") or "").strip()
            if not txt:
                continue
            if language == "ja":
                # Japanese averages ~2.4 characters per English-equivalent spoken word
                total += max(1, int(round(len(re.sub(r"\s+", "", txt)) / 2.4)))
            elif language == "ko":
                # Korean eojeol words are slightly denser (~1.25x English word duration)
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
        plus automatic continuation chapters until spec.min_words is reached.
        """
        lang = channel["language"]
        lang_name = channel["language_name"]
        brand_name = channel["brand_name"]
        num_chapters = 4 if spec.name == "medium" else 10
        target_min_label = "10-minute" if spec.name == "medium" else "35-minute"

        outline_prompt = f"""You are the Executive Producer of "{brand_name}" ({lang_name}).
Master Topic: "{master_topic}"
Niche: {NICHE_DESCRIPTION}.

Create a {num_chapters}-chapter documentary outline for a {target_min_label} documentary film.
Each chapter must explore a distinct historical layer, artifact analysis, ancient engineering clue, or suppressed discovery.
Return JSON only:
{{
  "title": "High-CTR documentary title in {lang_name} (max 75 chars)",
  "thumbnail_text": "2-3 punchy words in {lang_name}",
  "description": "Detailed 2-paragraph documentary description in {lang_name} with 5 hashtags",
  "tags": ["tag1", "tag2", "tag3", "tag4", "tag5", "tag6", "tag7"],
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
        scenes_per_chapter = max(6, spec.min_scenes // num_chapters)
        words_per_chapter = max(380, spec.target_duration * 2 // num_chapters)

        def _append_chapter(ch_idx: int, ch_title: str, ch_focus: str, is_extra: bool = False) -> None:
            if ch_idx == 0:
                hook_note = (
                    "Start the very first 2-3 seconds with a shocking Curiosity-Gap Scroll-Stopper hook "
                    "and sustain deep mystery."
                )
            elif is_extra:
                prev_tail = all_scenes[-1]["narration"][-140:] if all_scenes else master_topic
                hook_note = (
                    f'Continue seamlessly after: "...{prev_tail}" — reveal an overlooked forensic detail, '
                    "comparative ancient site, or modern scientific anomaly without repeating earlier points."
                )
            else:
                hook_note = "Transition seamlessly from the previous chapter with escalating mystery and open loops."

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
      "narration": "Detailed, atmospheric documentary narration in {lang_name} (never brief summaries)",
      "visual_prompt": "Stylized dark cinematic digital illustration..."
    }}
  ]
}}"""
            ch_data = self._generate_json(ch_prompt)
            for sc in ch_data.get("scenes", []):
                if sc.get("narration") and sc.get("visual_prompt"):
                    all_scenes.append(
                        {
                            "narration": str(sc["narration"]).strip(),
                            "visual_prompt": str(sc["visual_prompt"]).strip(),
                        }
                    )

        for idx, ch in enumerate(chapters):
            _append_chapter(idx, str(ch.get("chapter_title", f"Part {idx + 1}")), str(ch.get("focus", master_topic)))

        # Guarantee minimum length for 8-12m and 30-40m by adding continuation chapters if Gemini wrote short
        max_extra = 3 if spec.name == "medium" else 5
        extra_i = 0
        while self._estimate_spoken_words(all_scenes, lang) < spec.min_words and extra_i < max_extra:
            _append_chapter(
                len(chapters) + extra_i,
                f"Hidden Evidence & Unanswered Anomalies ({extra_i + 1})",
                f"Further unexplored archaeological evidence and structural paradoxes of {master_topic}",
                is_extra=True,
            )
            extra_i += 1

        payload = {
            "title": outline.get("title", master_topic),
            "thumbnail_text": outline.get("thumbnail_text", "HIDDEN RELIC"),
            "description": outline.get("description", channel["channel_description"]),
            "tags": outline.get("tags", channel["youtube_keywords"]),
            "sfx_mood": outline.get("sfx_mood", "space"),
            "scenes": all_scenes,
        }
        return self._normalize_script_payload(payload, channel, spec)

    def _normalize_script_payload(
        self, data: Dict[str, Any], channel: Dict[str, Any], spec: Any
    ) -> Dict[str, Any]:
        scenes = [
            {
                "narration": str(s.get("narration", "")).strip(),
                "visual_prompt": str(s.get("visual_prompt", "")).strip(),
            }
            for s in data.get("scenes", [])
            if str(s.get("narration", "")).strip()
        ]
        tags = list(dict.fromkeys((data.get("tags") or []) + channel.get("youtube_keywords", [])))
        return {
            "language": channel["language"],
            "title": str(data.get("title", "Ancient Mystery")).strip()[:95],
            "thumbnail_text": str(data.get("thumbnail_text", "LOST RELIC")).strip()[:36],
            "description": str(
                data.get("description", channel.get("channel_description", ""))
            ).strip(),
            "tags": tags[:15],
            "sfx_mood": str(data.get("sfx_mood", "space")).strip().lower(),
            "scenes": scenes,
            "target_format": spec.name,
        }
