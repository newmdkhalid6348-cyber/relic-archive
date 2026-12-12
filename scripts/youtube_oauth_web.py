"""One-click local web portal for authorizing all 7 Relic Archive YouTube channels."""

from __future__ import annotations

import html
import os
import re
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.config import BASE_DIR, get_channels
from engine.publisher import Publisher

PORT = 8765
REDIRECT_URI = f"http://localhost:{PORT}/"
SCOPES = " ".join(
    [
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/youtube",
        "https://www.googleapis.com/auth/youtube.readonly",
    ]
)

STATUS_MAP: dict[str, str] = {}


def _upsert_env(key: str, value: str) -> None:
    env_path = BASE_DIR / ".env"
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
    if pattern.search(text):
        text = pattern.sub(f"{key}={value}", text, count=1)
    else:
        text = text.rstrip("\n") + f"\n{key}={value}\n"
    env_path.write_text(text, encoding="utf-8")
    os.environ[key] = value


class OAuthHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send_html(self, body: str, status: int = 200) -> None:
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)

        if "code" in qs and "state" in qs:
            self._handle_callback(qs["code"][0], qs["state"][0])
            return

        if parsed.path.startswith("/auth/"):
            lang = parsed.path.split("/auth/", 1)[1].strip()
            self._redirect_to_google(lang)
            return

        self._render_home(qs.get("msg", [""])[0])

    def _redirect_to_google(self, lang: str) -> None:
        client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
        params = urllib.parse.urlencode(
            {
                "client_id": client_id,
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "scope": SCOPES,
                "access_type": "offline",
                "prompt": "consent",
                "state": lang,
            }
        )
        url = f"https://accounts.google.com/o/oauth2/v2/auth?{params}"
        self.send_response(302)
        self.send_header("Location", url)
        self.end_headers()

    def _handle_callback(self, code: str, lang: str) -> None:
        client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
        client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
        ch = next((c for c in get_channels("all") if c["language"] == lang), None)
        if not ch:
            self._render_home(f"Unknown language: {lang}")
            return

        resp = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": REDIRECT_URI,
                "grant_type": "authorization_code",
            },
            timeout=30,
        )
        data = resp.json()
        rt = data.get("refresh_token", "")
        if not rt:
            err = data.get("error_description") or data.get("error") or "No refresh_token returned"
            STATUS_MAP[lang] = f"Error: {err}"
            self._redirect_home(f"{ch['brand_name']}: {err}")
            return

        _upsert_env(ch["youtube_token_env"], rt)
        msg = f"{ch['brand_name']} connected!"
        try:
            res = Publisher().configure_youtube_channel_metadata(ch)
            if res.get("status") == "updated":
                msg = f"{ch['brand_name']} connected + Country/Keywords set ({res.get('channel_id')})"
        except Exception as exc:
            msg = f"{ch['brand_name']} connected (metadata note: {str(exc)[:60]})"
        STATUS_MAP[lang] = msg
        self._redirect_home(msg)

    def _redirect_home(self, msg: str) -> None:
        loc = "/?" + urllib.parse.urlencode({"msg": msg})
        self.send_response(302)
        self.send_header("Location", loc)
        self.end_headers()

    def _render_home(self, msg: str = "") -> None:
        rows = []
        done_count = 0
        for ch in get_channels("all"):
            lang = ch["language"]
            has_tok = bool(os.getenv(ch["youtube_token_env"], "").strip())
            if has_tok:
                done_count += 1
            badge = (
                "<span style='color:#4ade80;font-weight:bold'>✅ Connected</span>"
                if has_tok
                else "<span style='color:#facc15'>⏳ Pending</span>"
            )
            note = html.escape(STATUS_MAP.get(lang, ""))
            rows.append(
                f"<tr>"
                f"<td><b>{html.escape(ch['brand_name'])}</b> ({lang.upper()})</td>"
                f"<td>{ch['target_country']}</td>"
                f"<td>{badge}<br><small style='color:#9ca3af'>{note}</small></td>"
                f"<td><a class='btn' href='/auth/{lang}'>{'Re-connect' if has_tok else 'Allow Channel'}</a></td>"
                f"</tr>"
            )
        banner = (
            f"<div style='background:#1f2937;border-left:4px solid #D4AF37;padding:10px;margin-bottom:16px'>{html.escape(msg)}</div>"
            if msg
            else ""
        )
        page = f"""<!doctype html><html><head><meta charset='utf-8'><title>Relic Archive YouTube OAuth</title>
        <style>
        body{{background:#0B0C10;color:#F5F2EB;font-family:system-ui,sans-serif;max-width:860px;margin:40px auto;padding:0 16px}}
        h1{{color:#D4AF37}} table{{width:100%;border-collapse:collapse;background:#14161d;border-radius:8px;overflow:hidden}}
        td,th{{padding:14px;border-bottom:1px solid #262a36;text-align:left}}
        .btn{{background:#D4AF37;color:#0B0C10;padding:8px 14px;border-radius:6px;text-decoration:none;font-weight:700;display:inline-block}}
        </style></head><body>
        <h1>🏛️ Relic Archive — 7 YouTube Channels Setup ({done_count}/7)</h1>
        {banner}
        <p>প্রতিটি ভাষার পাশে <b>Allow Channel</b> বাটনে ক্লিক করে সঠিক YouTube চ্যানেলটি সিলেক্ট ও Allow করুন।</p>
        <table><tr><th>Channel</th><th>Target Country</th><th>Status</th><th>Action</th></tr>
        {''.join(rows)}
        </table></body></html>"""
        self._send_html(page)


if __name__ == "__main__":
    server = HTTPServer(("localhost", PORT), OAuthHandler)
    print(f"Relic Archive YouTube OAuth Portal running at http://localhost:{PORT}/", flush=True)
    server.serve_forever()
