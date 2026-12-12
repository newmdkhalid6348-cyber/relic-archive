/**
 * Relic Archive — Serverless Cloudflare Worker Telegram Status Bot
 * Supports: /check, /chack, /status, check, chack
 */

const CHANNELS = [
  { lang: "en", name: "Relic Archive", ytEnv: "YOUTUBE_REFRESH_TOKEN", fbIdEnv: "FB_PAGE_ID", fbTokEnv: "FB_PAGE_ACCESS_TOKEN" },
  { lang: "es", name: "Relic Archive Español", ytEnv: "YOUTUBE_REFRESH_TOKEN_ES", fbIdEnv: "FB_PAGE_ID_ES", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_ES" },
  { lang: "de", name: "Relic Archive Deutsch", ytEnv: "YOUTUBE_REFRESH_TOKEN_DE", fbIdEnv: "FB_PAGE_ID_DE", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_DE" },
  { lang: "fr", name: "Relic Archive Français", ytEnv: "YOUTUBE_REFRESH_TOKEN_FR", fbIdEnv: "FB_PAGE_ID_FR", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_FR" },
  { lang: "pt", name: "Relic Archive Português", ytEnv: "YOUTUBE_REFRESH_TOKEN_PT", fbIdEnv: "FB_PAGE_ID_PT", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_PT" },
  { lang: "ja", name: "Relic Archive 日本語", ytEnv: "YOUTUBE_REFRESH_TOKEN_JA", fbIdEnv: "FB_PAGE_ID_JA", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_JA" },
  { lang: "ko", name: "Relic Archive 한국어", ytEnv: "YOUTUBE_REFRESH_TOKEN_KO", fbIdEnv: "FB_PAGE_ID_KO", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_KO" }
];

const TRIGGERS = new Set(["/check", "/chack", "/status", "check", "chack"]);

async function refreshYouTubeAccessToken(refreshToken, env) {
  const resp = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      client_id: env.YOUTUBE_CLIENT_ID || "",
      client_secret: env.YOUTUBE_CLIENT_SECRET || "",
      refresh_token: refreshToken,
      grant_type: "refresh_token"
    })
  });
  if (!resp.ok) return null;
  const data = await resp.json();
  return data.access_token || null;
}

async function checkYouTube(ch, env) {
  const rt = env[ch.ytEnv];
  if (!rt || !env.YOUTUBE_CLIENT_ID || !env.YOUTUBE_CLIENT_SECRET) {
    return `  YT: Not configured`;
  }
  const token = await refreshYouTubeAccessToken(rt, env);
  if (!token) return `  YT: Auth refresh failed`;
  const resp = await fetch("https://www.googleapis.com/youtube/v3/channels?part=statistics,status&mine=true", {
    headers: { Authorization: `Bearer ${token}` }
  });
  if (!resp.ok) return `  YT: HTTP ${resp.status}`;
  const data = await resp.json();
  const item = (data.items || [])[0];
  if (!item) return `  YT: No channel`;
  const s = item.statistics || {};
  return `  YT: ${s.subscriberCount || 0} subs | ${s.viewCount || 0} views | ${s.videoCount || 0} vids`;
}

async function checkFacebook(ch, env) {
  const pageId = env[ch.fbIdEnv];
  const token = env[ch.fbTokEnv];
  if (!pageId || !token) return `  FB: Not configured`;
  const resp = await fetch(
    `https://graph.facebook.com/v21.0/${pageId}?fields=followers_count,fan_count&access_token=${encodeURIComponent(token)}`
  );
  if (!resp.ok) return `  FB: HTTP ${resp.status}`;
  const data = await resp.json();
  const followers = data.followers_count ?? data.fan_count ?? 0;
  return `  FB: ${followers} followers | Clean`;
}

async function sendTelegram(chatId, text, env) {
  await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      chat_id: chatId,
      text: text.slice(0, 4000),
      parse_mode: "HTML",
      disable_web_page_preview: true
    })
  });
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") {
      return new Response("Relic Archive Status Bot Worker OK", { status: 200 });
    }
    const update = await request.json();
    const msg = update.message || {};
    const chatId = msg.chat && msg.chat.id;
    const cmd = ((msg.text || "").trim().toLowerCase().split(/\s+/)[0]) || "";

    if (!chatId || !TRIGGERS.has(cmd)) {
      return new Response("OK", { status: 200 });
    }

    const lines = ["🏛️ <b>Relic Archive — Live 14-Platform Status</b>\n"];
    for (const ch of CHANNELS) {
      const [yt, fb] = await Promise.all([checkYouTube(ch, env), checkFacebook(ch, env)]);
      lines.push(`<b>${ch.name}</b> (${ch.lang.toUpperCase()})`);
      lines.push(yt);
      lines.push(fb);
      lines.push("");
    }
    await sendTelegram(chatId, lines.join("\n"), env);
    return new Response("OK", { status: 200 });
  }
};
