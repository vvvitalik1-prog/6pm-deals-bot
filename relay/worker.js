// Telegram relay for @znyzhky_usa_eu_bot (Cloudflare Worker, free tier).
// Clients talk only to the bot; the owner receives every client message in the bot chat and answers by
// REPLYING to it. The owner's own Telegram account is never shown to clients.
// Stateless: every message the owner gets carries a tag "#c<client chat id>"; a reply is routed by that tag.
//
// Env (Cloudflare secrets/vars): TELEGRAM_BOT_TOKEN (secret), OWNER_CHAT_ID (var), WEBHOOK_SECRET (secret).
// Routes: POST /webhook (Telegram, checked by secret header), GET /setup?key=WEBHOOK_SECRET (registers webhook).

const STORES = { "6pm": "https://www.6pm.com", zap: "https://www.zappos.com" };

async function tg(env, method, body) {
  const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  return r.json();
}

function who(m) {
  const u = m.from || {};
  const name = [u.first_name, u.last_name].filter(Boolean).join(" ") || "Клієнт";
  return `${name}${u.username ? " (@" + u.username + ")" : ""}`;
}

async function productTitle(url) {
  try {
    const r = await fetch(url, { headers: { "user-agent": "Mozilla/5.0" }, cf: { cacheTtl: 3600 } });
    const t = (await r.text()).match(/<title>([^<]+)<\/title>/i);
    if (!t) return null;
    return t[1].replace(/&#x27;|&#39;/g, "'").replace(/&amp;/g, "&").replace(/&quot;/g, '"').replace(/&#8482;|™/g, "")
      .replace(/^(Women|Men|Kids)'s\s+/i, "").replace(/\s*\|.*$/, "").trim();
  } catch { return null; }
}

async function handleClient(env, m) {
  const chat = m.chat.id;
  const tag = `#c${chat}`;
  const text = m.text || "";
  const start = text.match(/^\/start(?:\s+o_([a-z0-9]+)_(\d+)_(\d+))?/);
  if (start) {
    if (start[1] && STORES[start[1]]) {
      const url = `${STORES[start[1]]}/product/${start[2]}/color/${start[3]}`;
      const title = await productTitle(url);
      await tg(env, "sendMessage", { chat_id: chat, text:
        `Дякуємо за інтерес${title ? " до «" + title + "»" : ""}! 🙌\n\n` +
        "Напишіть, будь ласка, одним повідомленням:\n• розмір\n• ім'я та прізвище\n• місто і номер відділення Нової пошти\n\n" +
        "Товар замовляється на ваше ім'я та адресу прямо з іноземного сайту; повернення чи обмін у іноземний магазин " +
        "ви оформлюєте самостійно.\n\nМенеджер перевірить наявність і надішле реквізити для оплати тут, у цьому чаті." });
      await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, disable_web_page_preview: true, text:
        `🛒 Нове замовлення від ${who(m)} ${tag}\n${title || "товар"}\n${url}\n\nВідповідайте реплаєм на це повідомлення.` });
    } else {
      await tg(env, "sendMessage", { chat_id: chat, text:
        "Вітаємо! Тут можна замовити товари з каналу «Брендові знижки: США та Європа». " +
        "Натисніть «Замовити» під товаром або напишіть, що вас цікавить — менеджер відповість тут." });
    }
    return;
  }
  // any other client message -> owner, tagged
  if (m.text) {
    await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, text: `💬 ${who(m)} ${tag}:\n${m.text}` });
  } else {
    const r = await tg(env, "copyMessage", { chat_id: env.OWNER_CHAT_ID, from_chat_id: chat, message_id: m.message_id,
      caption: `💬 ${who(m)} ${tag}${m.caption ? ":\n" + m.caption : ""}` });
    if (!r.ok) {  // e.g. stickers cannot carry a caption
      await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, text: `💬 ${who(m)} ${tag} надіслав(ла):` });
      await tg(env, "copyMessage", { chat_id: env.OWNER_CHAT_ID, from_chat_id: chat, message_id: m.message_id });
    }
  }
}

async function handleOwner(env, m) {
  const ref = m.reply_to_message;
  const src = ref && (ref.text || ref.caption || "");
  const t = src && src.match(/#c(-?\d+)/);
  if (!t) {
    await tg(env, "sendMessage", { chat_id: m.chat.id, text:
      "Щоб відповісти клієнту, зробіть «Відповісти» (reply) на його повідомлення з позначкою #c…" });
    return;
  }
  // text goes out as a fresh bot message (no trace of the owner); media is copied anonymously
  const r = m.text
    ? await tg(env, "sendMessage", { chat_id: Number(t[1]), text: m.text })
    : await tg(env, "copyMessage", { chat_id: Number(t[1]), from_chat_id: m.chat.id, message_id: m.message_id });
  await tg(env, "sendMessage", { chat_id: m.chat.id, reply_to_message_id: m.message_id,
    text: r.ok ? "✓ надіслано клієнту" : `✗ не надіслано: ${r.description || "помилка"}` });
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname === "/setup" && url.searchParams.get("key") === env.WEBHOOK_SECRET) {
      const r = await tg(env, "setWebhook", { url: `${url.origin}/webhook`, secret_token: env.WEBHOOK_SECRET,
        allowed_updates: ["message"], drop_pending_updates: true });
      return new Response(JSON.stringify({ ok: r.ok, description: r.description }), { headers: { "content-type": "application/json" } });
    }
    if (url.pathname !== "/webhook" || req.method !== "POST"
        || req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
      return new Response("ok");
    }
    const upd = await req.json();
    const m = upd.message;
    if (m && m.chat && m.chat.type === "private") {
      try {
        const isOwner = String(m.chat.id) === String(env.OWNER_CHAT_ID);
        // the owner pressing "Замовити" sees exactly what a client sees (preview / self-test)
        if (isOwner && !(m.text || "").startsWith("/start")) await handleOwner(env, m);
        else await handleClient(env, m);
      } catch (e) { /* never make Telegram retry forever */ }
    }
    return new Response("ok");
  },
};
