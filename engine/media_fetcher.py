"""Visual fetcher: Cloudflare Workers AI Flux-1-Schnell primary + Pixabay HD photo fallback."""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from PIL import Image, ImageDraw

from engine.config import THEME_GOLD_RGB, THEME_OBSIDIAN_RGB
from engine.db import DatabaseClient

HUMAN_BLOCKLIST = {
    "woman",
    "women",
    "girl",
    "female",
    "lady",
    "man",
    "men",
    "boy",
    "male",
    "person",
    "people",
    "human",
    "humans",
    "face",
    "faces",
    "portrait",
    "portraits",
    "model",
    "crowd",
    "selfie",
    "actor",
    "actress",
    "child",
    "kid",
    "baby",
    "couple",
    "eyes",
    "lips",
    "singer",
    "hoodie",
    "hand",
    "hands",
}

AMBIGUOUS_QUERY_WORDS = {
    "web",
    "titan",
    "person",
    "face",
    "human",
    "people",
    "man",
    "woman",
    "portrait",
}

STRICT_NO_HUMAN_SUFFIX = (
    "strictly no humans, no people, no faces, no portraits, no women, no men, "
    "purely inanimate environment, architecture, artifacts, or cosmic scenery"
)

OFF_TOPIC_STOCK_BLOCKLIST = {
    "schoolbus",
    "bus",
    "pumpkin",
    "pumpkins",
    "halloween",
    "flower",
    "flowers",
    "floral",
    "rose",
    "roses",
    "tulip",
    "blossom",
    "bouquet",
    "car",
    "cars",
    "automobile",
    "vehicle",
    "vehicles",
    "traffic",
    "highway",
    "truck",
    "drone",
    "drones",
    "quadcopter",
    "uav",
    "code",
    "coding",
    "programming",
    "programmer",
    "laptop",
    "computer",
    "software",
    "keyboard",
    "smartphone",
    "office",
    "cyber",
    "food",
    "coffee",
    "cooking",
    "cat",
    "dog",
    "wedding",
    "party",
    "beach",
    "shopping",
    "fashion",
    "makeup",
    "soccer",
    "football",
}

OFF_TOPIC_PHRASES = (
    "school bus",
    "source code",
    "computer screen",
    "modern car",
    "sports car",
    "aerial drone",
)

RELIC_DOMAIN_ANCHORS = {
    "ancient", "archaeolog", "relic", "artifact", "artefact", "ruin", "temple", "stone",
    "monolith", "megalith", "pyramid", "tomb", "bronze", "gold", "iron", "alloy", "metal",
    "metallurg", "forge", "pillar", "carving", "architecture", "arch", "tunnel", "cavern",
    "labyrinth", "museum", "inscription", "tablet", "scroll", "chamber", "vault", "granite",
}

NEGATIVE_BROLL_SUFFIX = (
    "no school bus, no pumpkin, no flowers, no cars, no drones, no computer code, "
    "no modern vehicles, no laptops, no modern electronics, no off-topic stock imagery, "
    "no gibberish text, no broken letters, no synthetic words on artifacts, "
    "no random English letters on textures, no 2D cutouts, no flat clipart, "
    "no pastel background, no bright white isolated background, no stickers, no infographic labels, "
    "no color bars, no TV test pattern, no glitch artifacts, no modern abandoned ruins, no graffiti"
)

HOOK_ARCHIVE_LOCK_SUFFIX = (
    "archaeology museum archive shot, ancient monolithic relic focal point, "
    "dramatic chiaroscuro museum lighting, strictly pre-modern antiquity, zero modern ruins"
)

MODERN_RUINS_AND_GLITCH_TERMS = {
    "colorbar",
    "colorbars",
    "smpte",
    "glitch",
    "graffiti",
    "demolition",
    "rubble",
    "warzone",
    "bombing",
    "chernobyl",
    "factory",
    "warehouse",
}

MODERN_RUINS_AND_GLITCH_PHRASES = (
    "color bar",
    "test pattern",
    "tv screen",
    "static noise",
    "broken screen",
    "modern ruin",
    "modern ruins",
    "abandoned building",
    "abandoned factory",
    "concrete building",
    "war zone",
    "urban decay",
)

ARTIFACT_AND_CUTOUT_TERMS = {
    "cutout",
    "clipart",
    "vector",
    "sticker",
    "stickers",
    "pastel",
    "cartoon",
    "flat",
    "infographic",
    "mockup",
    "flyer",
    "poster",
    "typography",
    "gibberish",
    "gboy",
    "triact",
}

ARTIFACT_AND_CUTOUT_PHRASES = (
    "white background",
    "pastel background",
    "2d cutout",
    "flat design",
    "isolated on white",
    "broken text",
    "garbled text",
    "synthetic text",
)

THIRD_PARTY_WATERMARK_TERMS = {
    "national geographic",
    "natgeo",
    "nat geo",
    "yellow border",
    "yellow frame",
    "shutterstock",
    "gettyimages",
    "getty images",
    "getty",
    "istock",
    "istockphoto",
    "alamy",
    "adobe stock",
    "adobestock",
    "depositphotos",
    "dreamstime",
    "123rf",
    "vecteezy",
    "stock photo",
    "watermark",
}

FORBIDDEN_TERMS_RE = re.compile(
    r"\b("
    + "|".join(
        sorted(
            HUMAN_BLOCKLIST
            | {
                "watermark",
                "watermarks",
                "logo",
                "text",
                "signature",
                "brand",
                "copyright",
                "statue",
                "bust",
                "photorealistic",
                "shutterstock",
                "getty",
                "istock",
                "alamy",
                "natgeo",
            }
        )
    )
    + r")\b",
    re.IGNORECASE,
)


def sanitize_flux_prompt(raw_prompt: str) -> str:
    """Enforce Relic Archive faceless dark cinematic illustration style & strip risk terms."""
    cleaned = FORBIDDEN_TERMS_RE.sub("", raw_prompt or "").strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,.-")
    return (
        f"{cleaned}. Stylized dark cinematic digital illustration, ancient artwork, "
        "archaeology metallurgy and ancient architecture focus, dramatic shadows, Dark Obsidian shadows, "
        f"Antique Gold rim lighting, {STRICT_NO_HUMAN_SUFFIX}, {NEGATIVE_BROLL_SUFFIX}, "
        "no text, no watermarks, no third-party logos, no National Geographic yellow border, "
        "no magazine frame, ultra detailed museum atmosphere."
    )


def is_clean_inanimate_hit(hit: Dict[str, Any]) -> bool:
    """Reject low-res, human/portrait, watermarked, or off-topic (bus/pumpkin/flower/car/drone/code) stock."""
    w = int(hit.get("imageWidth") or 0)
    h = int(hit.get("imageHeight") or 0)
    if (w and w < 800) or (h and h < 800):
        return False
    parts = [
        str(hit.get("alt", "")),
        str(hit.get("tags", "")),
        str(hit.get("title", "")),
        str(hit.get("url", "")),
        str(hit.get("pageURL", "")),
        str(hit.get("largeImageURL", "")),
        str(hit.get("webformatURL", "")),
    ]
    combined = " ".join(parts).lower()
    if any(term in combined for term in THIRD_PARTY_WATERMARK_TERMS):
        return False
    if any(phrase in combined for phrase in OFF_TOPIC_PHRASES):
        return False
    if any(phrase in combined for phrase in ARTIFACT_AND_CUTOUT_PHRASES):
        return False
    if any(phrase in combined for phrase in MODERN_RUINS_AND_GLITCH_PHRASES):
        return False
    tokens = set(re.findall(r"[a-z]+", combined))
    if tokens & HUMAN_BLOCKLIST:
        return False
    if tokens & OFF_TOPIC_STOCK_BLOCKLIST:
        return False
    if tokens & ARTIFACT_AND_CUTOUT_TERMS:
        return False
    if tokens & MODERN_RUINS_AND_GLITCH_TERMS:
        return False
    return True


def is_valid_non_glitch_image(img_path: Path) -> bool:
    """
    Reject corrupted/unreadable images, solid blank frames, and synthetic TV color-bar
    test patterns (vertical high-saturation uniform stripes with near-zero vertical texture).
    """
    if not img_path.exists() or img_path.stat().st_size < 1024:
        return False
    try:
        with Image.open(img_path) as im:
            rgb = im.convert("RGB").resize((64, 36))
            px = list(rgb.getdata())
    except Exception:
        return False

    w, h = 64, 36
    # 1. Global luminance variance check (reject flat solid/blank corrupted frames)
    lums = [0.299 * r + 0.587 * g + 0.114 * b for r, g, b in px]
    mean_l = sum(lums) / len(lums)
    var_l = sum((v - mean_l) ** 2 for v in lums) / len(lums)
    if var_l < 18.0:
        return False

    # 2. Vertical color-bar / SMPTE stripe check across upper half
    vert_diffs = []
    high_sat_cols = 0
    col_rgbs = []
    for x in range(w):
        col = [px[y * w + x] for y in range(2, h // 2)]
        avg_r = sum(c[0] for c in col) / len(col)
        avg_g = sum(c[1] for c in col) / len(col)
        avg_b = sum(c[2] for c in col) / len(col)
        col_rgbs.append((avg_r, avg_g, avg_b))
        c_max = max(avg_r, avg_g, avg_b)
        c_min = min(avg_r, avg_g, avg_b)
        if c_max > 140 and (c_max - c_min) > 110:
            high_sat_cols += 1
        for i in range(len(col) - 1):
            dr = abs(col[i][0] - col[i + 1][0])
            dg = abs(col[i][1] - col[i + 1][1])
            db = abs(col[i][2] - col[i + 1][2])
            vert_diffs.append(dr + dg + db)

    avg_vert_diff = sum(vert_diffs) / max(1, len(vert_diffs))
    # Count sharp vertical color transitions between adjacent columns
    sharp_jumps = 0
    for x in range(w - 1):
        jump = (
            abs(col_rgbs[x][0] - col_rgbs[x + 1][0])
            + abs(col_rgbs[x][1] - col_rgbs[x + 1][1])
            + abs(col_rgbs[x][2] - col_rgbs[x + 1][2])
        )
        if jump > 160:
            sharp_jumps += 1

    if avg_vert_diff < 12.0 and high_sat_cols >= int(w * 0.45) and sharp_jumps >= 3:
        return False
    return True


def build_inanimate_stock_queries(prompt: str) -> List[str]:
    """Build explicit archaeology/metallurgy/architecture queries excluding human & off-topic words."""
    blocked = HUMAN_BLOCKLIST | AMBIGUOUS_QUERY_WORDS | OFF_TOPIC_STOCK_BLOCKLIST
    raw_words = re.findall(r"[a-zA-Z]{4,}", prompt or "")
    clean_words = [w.lower() for w in raw_words if w.lower() not in blocked]
    seen = set()
    query_words = [w for w in clean_words if not (w in seen or seen.add(w))][:4]

    candidates: List[str] = []
    if query_words:
        q_str = " ".join(query_words)
        has_anchor = any(a in q_str for a in RELIC_DOMAIN_ANCHORS)
        candidates.append(q_str if has_anchor else f"ancient archaeology {q_str}")
        if len(query_words) > 2:
            q_short = " ".join(query_words[:2])
            candidates.append(q_short if has_anchor else f"ancient ruins {q_short}")

    candidates.extend(
        [
            "ancient stone ruins architecture",
            "ancient bronze artifact museum",
            "subterranean stone chamber temple",
            "egypt pyramid monolith architecture",
            "antique metal engraving relic",
            "archaeological excavation stone walls",
        ]
    )
    return candidates


class MediaFetcher:
    def __init__(self, db: DatabaseClient) -> None:
        self.db = db
        self.cf_account = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
        self.cf_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
        self.pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
        self.flux_exhausted = False
        self._session_used_ids: set[str] = set()

    def fetch_scene_image(
        self,
        prompt: str,
        out_path: Path,
        width: int,
        height: int,
        language: str = "en",
        exclude_ids: Optional[set[str]] = None,
        is_hook: bool = False,
    ) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        effective_prompt = f"{prompt}, {HOOK_ARCHIVE_LOCK_SUFFIX}" if is_hook else prompt
        safe_prompt = sanitize_flux_prompt(effective_prompt)

        # 1. Primary: Cloudflare Workers AI Flux-1-Schnell
        if not self.flux_exhausted and self.cf_account and self.cf_token:
            if self._try_cloudflare_flux(safe_prompt, out_path, width, height):
                if is_valid_non_glitch_image(out_path):
                    return out_path
                out_path.unlink(missing_ok=True)

        # 2. Secondary: Pixabay HD still photos (never video/audio, never repeated within a video)
        if self.pixabay_key:
            orientation = "vertical" if height > width else "horizontal"
            if self._try_pixabay_photo(
                effective_prompt,
                out_path,
                width,
                height,
                orientation,
                language,
                exclude_ids=exclude_ids,
            ):
                if is_valid_non_glitch_image(out_path):
                    return out_path
                out_path.unlink(missing_ok=True)

        # 3. Emergency atmospheric Obsidian & Gold fallback plate
        return self._generate_fallback_plate(out_path, width, height)

    def _try_cloudflare_flux(
        self, prompt: str, out_path: Path, width: int, height: int
    ) -> bool:
        url = (
            f"https://api.cloudflare.com/client/v4/accounts/{self.cf_account}"
            "/ai/run/@cf/black-forest-labs/flux-1-schnell"
        )
        headers = {
            "Authorization": f"Bearer {self.cf_token}",
            "Content-Type": "application/json",
        }
        payload = {"prompt": prompt, "steps": 4}
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=90)
            if resp.status_code == 429:
                self.flux_exhausted = True
                return False
            data = resp.json()
            errors = data.get("errors") or []
            if any(e.get("code") == 4006 for e in errors) or resp.status_code == 429:
                self.flux_exhausted = True
                return False
            if not resp.ok or not data.get("success", True):
                return False

            b64_img = (data.get("result") or {}).get("image")
            if not b64_img:
                return False
            raw_bytes = base64.b64decode(b64_img)
            tmp_raw = out_path.with_suffix(".raw.png")
            tmp_raw.write_bytes(raw_bytes)
            self._crop_resize(tmp_raw, out_path, width, height)
            tmp_raw.unlink(missing_ok=True)
            return True
        except Exception:
            return False

    def _try_pixabay_photo(
        self,
        prompt: str,
        out_path: Path,
        width: int,
        height: int,
        orientation: str,
        language: str,
        exclude_ids: Optional[set[str]] = None,
    ) -> bool:
        candidates = build_inanimate_stock_queries(prompt)
        blocked_ids = set(self._session_used_ids)
        if exclude_ids:
            blocked_ids.update(exclude_ids)

        fallback_hits = []
        for q in candidates:
            for page in (1, 2):
                params = {
                    "key": self.pixabay_key,
                    "q": q,
                    "image_type": "photo",
                    "orientation": orientation,
                    "safesearch": "true",
                    "per_page": 40,
                    "page": page,
                }
                try:
                    resp = requests.get("https://pixabay.com/api/", params=params, timeout=30)
                    if not resp.ok:
                        continue
                    hits = resp.json().get("hits") or []
                    if not hits:
                        break
                    for hit in hits:
                        if not is_clean_inanimate_hit(hit):
                            continue
                        mid = str(hit.get("id", ""))
                        img_url = hit.get("largeImageURL") or hit.get("webformatURL")
                        if not mid or not img_url or mid in blocked_ids:
                            continue
                        if self.db.is_media_used(mid, "pixabay"):
                            fallback_hits.append((mid, img_url))
                            continue
                        if self._download_pixabay_hit(img_url, out_path, width, height):
                            self.db.record_used_media(mid, "pixabay", language)
                            self._session_used_ids.add(mid)
                            if exclude_ids is not None:
                                exclude_ids.add(mid)
                            return True
                except Exception:
                    continue

        # Final resort before plain geometric plate: reuse a previously vetted HD photo NOT used in this video
        for mid, img_url in fallback_hits[:10]:
            if mid in blocked_ids:
                continue
            if self._download_pixabay_hit(img_url, out_path, width, height):
                self._session_used_ids.add(mid)
                if exclude_ids is not None:
                    exclude_ids.add(mid)
                return True
        return False

    def _download_pixabay_hit(
        self, img_url: str, out_path: Path, width: int, height: int
    ) -> bool:
        try:
            img_resp = requests.get(img_url, timeout=45)
            if not img_resp.ok:
                return False
            tmp_raw = out_path.with_suffix(".px.jpg")
            tmp_raw.write_bytes(img_resp.content)
            self._crop_resize(tmp_raw, out_path, width, height)
            tmp_raw.unlink(missing_ok=True)
            return True
        except Exception:
            return False

    @staticmethod
    def _crop_resize(src: Path, dst: Path, width: int, height: int) -> None:
        with Image.open(src) as img:
            img = img.convert("RGB")
            sw, sh = img.size
            target_ratio = width / height
            src_ratio = sw / sh
            if src_ratio > target_ratio:
                new_w = int(sh * target_ratio)
                left = (sw - new_w) // 2
                img = img.crop((left, 0, left + new_w, sh))
            else:
                new_h = int(sw / target_ratio)
                top = (sh - new_h) // 2
                img = img.crop((0, top, sw, top + new_h))
            img = img.resize((width, height), Image.Resampling.LANCZOS)
            img.save(dst, format="PNG", optimize=True)

    @staticmethod
    def _generate_fallback_plate(out_path: Path, width: int, height: int) -> Path:
        img = Image.new("RGB", (width, height), THEME_OBSIDIAN_RGB)
        draw = ImageDraw.Draw(img)
        cx, cy = width // 2, height // 2
        for r in range(min(width, height) // 2, 20, -40):
            draw.ellipse(
                (cx - r, cy - r, cx + r, cy + r),
                outline=THEME_GOLD_RGB,
                width=2,
            )
        img.save(out_path, format="PNG")
        return out_path
