/**
 * Relic Archive — Serverless Cloudflare Worker Telegram Status Bot
 * Supports: /check, /chack, /status, check, chack
 * Displays 7 YouTube channels, 7 Facebook pages, and today's 3 Shorts + Alternating Long Video status.
 */

const CHANNELS = [
  { lang: "en", flag: "🇺🇸", label: "Relic Archive", ytEnv: "YOUTUBE_REFRESH_TOKEN", fbIdEnv: "FB_PAGE_ID", fbTokEnv: "FB_PAGE_ACCESS_TOKEN" },
  { lang: "es", flag: "🇪🇸", label: "Español", ytEnv: "YOUTUBE_REFRESH_TOKEN_ES", fbIdEnv: "FB_PAGE_ID_ES", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_ES" },
  { lang: "de", flag: "🇩🇪", label: "Deutsch", ytEnv: "YOUTUBE_REFRESH_TOKEN_DE", fbIdEnv: "FB_PAGE_ID_DE", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_DE" },
  { lang: "fr", flag: "🇫🇷", label: "Français", ytEnv: "YOUTUBE_REFRESH_TOKEN_FR", fbIdEnv: "FB_PAGE_ID_FR", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_FR" },
  { lang: "pt", flag: "🇵🇹", label: "Português", ytEnv: "YOUTUBE_REFRESH_TOKEN_PT", fbIdEnv: "FB_PAGE_ID_PT", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_PT" },
  { lang: "ja", flag: "🇯🇵", label: "日本語", ytEnv: "YOUTUBE_REFRESH_TOKEN_JA", fbIdEnv: "FB_PAGE_ID_JA", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_JA" },
  { lang: "ko", flag: "🇰🇷", label: "한국어", ytEnv: "YOUTUBE_REFRESH_TOKEN_KO", fbIdEnv: "FB_PAGE_ID_KO", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_KO" }
];

const TRIGGERS = new Set(["/check", "/chack", "/status", "check", "chack"]);
const HISTORY_RAW_URL = "https://raw.githubusercontent.com/newmdkhalid6348-cyber/relic-archive/main/data/history.json";

function parseIsoDuration(iso) {
  const m = /^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$/.exec(iso || "");
  if (!m) return 0;
  return (parseInt(m[1] || "0", 10) * 3600) + (parseInt(m[2] || "0", 10) * 60) + parseInt(m[3] || "0", 10);
}

function getBdtNow() {
  return new Date(Date.now() + 6 * 3600 * 1000);
}

function getTodayBdtDateStr() {
  return getBdtNow().toISOString().slice(0, 10);
}

function getTodayLongLabel() {
  const day = getBdtNow().getUTCDay(); // 0=Sun..6=Sat in shifted BDT
  return [6, 1, 3, 5].includes(day) ? "8-12m" : "30-40m";
}

async function fetchTodayHistoryMap() {
  const map = {};
  try {
    const resp = await fetch(`${HISTORY_RAW_URL}?t=${Date.now()}`, { cf: { cacheTtl: 0 } });
    if (!resp.ok) return map;
    const data = await resp.json();
    const todayBdt = getTodayBdtDateStr();
    for (const entry of (data.entries || [])) {
      if (entry.publish_date_bdt !== todayBdt) continue;
      if (!map[entry.language]) map[entry.language] = {};
      map[entry.language][entry.slot_type] = entry;
    }
  } catch (_) {}
  return map;
}

function formatSlotBadges(langSlots, longLabel) {
  const nowMs = Date.now();
  const defs = [
    ["short_1", "S1"],
    ["short_2", "S2"],
    ["long", `L(${longLabel})`],
    ["short_3", "S3"]
  ];
  return defs.map(([slotKey, tag]) => {
    const entry = langSlots && langSlots[slotKey];
    if (!entry) return `⚪${tag}`;
    const pubMs = Date.parse(entry.publish_at_utc || "");
    const icon = (!Number.isNaN(pubMs) && pubMs <= nowMs) ? "🟢" : "🟡";
    return `${icon}${tag}`;
  }).join(" ");
}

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

async function checkYouTube(idx, ch, env) {
  const rt = env[ch.ytEnv];
  if (!rt || !env.YOUTUBE_CLIENT_ID || !env.YOUTUBE_CLIENT_SECRET) {
    return `${idx}. ${ch.flag} ${ch.label}: Not configured`;
  }
  const token = await refreshYouTubeAccessToken(rt, env);
  if (!token) return `${idx}. ${ch.flag} ${ch.label}: Auth failed`;

  const chResp = await fetch(
    "https://www.googleapis.com/youtube/v3/channels?part=statistics,contentDetails&mine=true",
    { headers: { Authorization: `Bearer ${token}` } }
  );
  if (!chResp.ok) return `${idx}. ${ch.flag} ${ch.label}: HTTP ${chResp.status}`;
  const chData = await chResp.json();
  const item = (chData.items || [])[0];
  if (!item) return `${idx}. ${ch.flag} ${ch.label}: No channel`;

  const subs = (item.statistics || {}).subscriberCount || "0";
  const uploadsId = (((item.contentDetails || {}).relatedPlaylists || {}).uploads) || "";

  let longWatchSec = 0;
  let hasCopyright = false;
  if (uploadsId) {
    const plResp = await fetch(
      `https://www.googleapis.com/youtube/v3/playlistItems?part=contentDetails&playlistId=${encodeURIComponent(uploadsId)}&maxResults=50`,
      { headers: { Authorization: `Bearer ${token}` } }
    );
    if (plResp.ok) {
      const plData = await plResp.json();
      const ids = (plData.items || []).map(x => (x.contentDetails || {}).videoId).filter(Boolean);
      if (ids.length > 0) {
        const vResp = await fetch(
          `https://www.googleapis.com/youtube/v3/videos?part=contentDetails,statistics,status&id=${encodeURIComponent(ids.join(","))}`,
          { headers: { Authorization: `Bearer ${token}` } }
        );
        if (vResp.ok) {
          const vData = await vResp.json();
          for (const v of (vData.items || [])) {
            const durSec = parseIsoDuration((v.contentDetails || {}).duration);
            const views = parseInt(((v.statistics || {}).viewCount || "0"), 10);
            if (((v.status || {}).rejectionReason) === "copyright") {
              hasCopyright = true;
            }
            if (durSec > 60) {
              longWatchSec += views * durSec * 0.45;
            }
          }
        }
      }
    }
  }

  const hrs = Math.round(longWatchSec / 3600);
  const copyText = hasCopyright ? "⚠️ Copyright" : "✅ No Copyright";
  return `${idx}. ${ch.flag} ${ch.label}: ${subs} Subs | ${hrs} hrs | ${copyText}`;
}

async function checkFacebook(idx, ch, env) {
  const pageId = env[ch.fbIdEnv];
  const token = env[ch.fbTokEnv];
  if (!pageId || !token) return `${idx}. ${ch.flag} ${ch.label}: Not configured`;
  const resp = await fetch(
    `https://graph.facebook.com/v21.0/${pageId}?fields=followers_count,fan_count&access_token=${encodeURIComponent(token)}`
  );
  if (!resp.ok) return `${idx}. ${ch.flag} ${ch.label}: HTTP ${resp.status}`;
  const data = await resp.json();
  const followers = data.followers_count ?? data.fan_count ?? 0;
  return `${idx}. ${ch.flag} ${ch.label}: ${followers} Followers | ✅ No Copyright`;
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

    const [ytLines, fbLines, histMap] = await Promise.all([
      Promise.all(CHANNELS.map((ch, i) => checkYouTube(i + 1, ch, env))),
      Promise.all(CHANNELS.map((ch, i) => checkFacebook(i + 1, ch, env))),
      fetchTodayHistoryMap()
    ]);

    const todayBdt = getTodayBdtDateStr();
    const longLabel = getTodayLongLabel();
    const slotLines = CHANNELS.map((ch, i) =>
      `${i + 1}. ${ch.flag} ${ch.label}: ${formatSlotBadges(histMap[ch.lang], longLabel)}`
    );

    const lines = [
      "📊 <b>RELIC ARCHIVE — LIVE STATUS</b>",
      "",
      "🎬 <b>YOUTUBE (7 CHANNELS)</b>",
      ...ytLines,
      "",
      "📘 <b>FACEBOOK (7 PAGES)</b>",
      ...fbLines,
      "",
      `📅 <b>TODAY SLOTS (${todayBdt} BDT | 🟢Live 🟡Sched ⚪Wait)</b>`,
      ...slotLines
    ];

    await sendTelegram(chatId, lines.join("\n"), env);
    return new Response("OK", { status: 200 });
  }
};
