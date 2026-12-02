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

const LINK_STARS_DEFAULT = 120;  // ≈ 100 UAH for the buyer

function productUrl(store, pid, cid) {
  return STORES[store] ? `${STORES[store]}/product/${pid}/color/${cid}` : null;
}

async function sendLinkInvoice(env, chat, store, pid, cid) {
  const url = productUrl(store, pid, cid);
  if (!url) return;
  const title = (await productTitle(url)) || "Товар зі знижкою";
  const stars = Number(env.LINK_STARS || LINK_STARS_DEFAULT);
  await tg(env, "sendInvoice", {
    chat_id: chat, title: title.length > 32 ? title.slice(0, 31) + "…" : title,
    description: `Пряме посилання на «${title}» в офіційному магазині США + покрокова інструкція, як замовити з доставкою ` +
      "Новою поштою. Наявність розмірів у магазині змінюється — перевірте розмір у пості перед оплатою.".slice(0, 255),
    payload: `l_${store}_${pid}_${cid}`, currency: "XTR", prices: [{ label: "Посилання на товар", amount: stars }],
  });
}

async function deliverLink(env, m) {
  const p = m.successful_payment;
  const g = (p.invoice_payload || "").match(/^l_([a-z0-9]+)_(\d+)_(\d+)$/);
  const url = g && productUrl(g[1], g[2], g[3]);
  await tg(env, "sendMessage", { chat_id: m.chat.id, disable_web_page_preview: false, text:
    `✅ Дякуємо за оплату! Ось товар:\n${url}\n\n` +
    "Як замовити самостійно:\n" +
    "1. Зареєструйтеся на npshopping.com (Нова пошта) — отримаєте свою адресу складу в США.\n" +
    "2. На сайті магазину оберіть розмір і оформіть замовлення як гість, вказавши адресу складу NP Shopping у США.\n" +
    "3. NP Shopping сам зареєструє посилку; доставка до вашого відділення — 1,5–3 тижні.\n" +
    "4. Посилка до €150 — без мита. Повернення чи обмін у магазин ви оформлюєте самостійно.\n\n" +
    "Посилання — цифровий товар, оплата не повертається. Питання — пишіть сюди." });
  await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, disable_web_page_preview: true, text:
    `💰 Продано посилання (${p.total_amount} ⭐) — ${who(m)} #c${m.chat.id}\n${url}\ncharge: ${p.telegram_payment_charge_id}` });
}

const PAY_TERMS =
  "💳 Оплата і умови\n\n" +
  "• «Посилання — 100 грн» (оплата Telegram Stars) — це цифровий товар: пряме посилання на товар в офіційному " +
  "іноземному магазині та інструкція, як його замовити. Посилання надсилається одразу після оплати.\n" +
  "• Наявність розмірів і ціни в іноземному магазині можуть змінитися — перевіряйте розмір у пості перед оплатою.\n" +
  "• Оскільки посилання передається одразу, оплата за нього не повертається.\n" +
  "• Замовлення, доставку, повернення чи обмін товару в іноземному магазині ви оформлюєте самостійно.\n\n" +
  "Якщо посилання не прийшло або є інше питання щодо оплати — напишіть сюди, менеджер відповість.";

async function handleClient(env, m) {
  if (m.successful_payment) return deliverLink(env, m);
  if (/^\/(paysupport|terms)\b/.test(m.text || "")) {
    await tg(env, "sendMessage", { chat_id: m.chat.id, text: PAY_TERMS });
    await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, text: `ℹ️ ${who(m)} #c${m.chat.id} відкрив(ла) /paysupport` });
    return;
  }
  const lk = (m.text || "").match(/^\/start\s+l_([a-z0-9]+)_(\d+)_(\d+)/);
  if (lk) return sendLinkInvoice(env, m.chat.id, lk[1], lk[2], lk[3]);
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
  if (ref && /^\/refund/.test(m.text || "")) {
    const c = (ref.text || "").match(/#c(\d+)[\s\S]*charge: (\S+)/);
    const r = c ? await tg(env, "refundStarPayment", { user_id: Number(c[1]), telegram_payment_charge_id: c[2] }) : { ok: false };
    await tg(env, "sendMessage", { chat_id: m.chat.id, text: r.ok ? "✓ Stars повернено" : "✗ не вдалося повернути" });
    return;
  }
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
      await tg(env, "setMyCommands", { commands: [
        { command: "start", description: "Почати" },
        { command: "paysupport", description: "Оплата і умови" },
        { command: "terms", description: "Умови покупки" }] });
      const r = await tg(env, "setWebhook", { url: `${url.origin}/webhook`, secret_token: env.WEBHOOK_SECRET,
        allowed_updates: ["message", "pre_checkout_query"], drop_pending_updates: true });
      return new Response(JSON.stringify({ ok: r.ok, description: r.description }), { headers: { "content-type": "application/json" } });
    }
    if (url.pathname !== "/webhook" || req.method !== "POST"
        || req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
      return new Response("ok");
    }
    const upd = await req.json();
    if (upd.pre_checkout_query) {  // Stars payment: always accept (digital goods delivered right after)
      await tg(env, "answerPreCheckoutQuery", { pre_checkout_query_id: upd.pre_checkout_query.id, ok: true });
      return new Response("ok");
    }
    const m = upd.message;
    if (m && m.chat && m.chat.type === "private") {
      try {
        const isOwner = String(m.chat.id) === String(env.OWNER_CHAT_ID);
        // the owner pressing "Замовити" sees exactly what a client sees (preview / self-test)
        if (isOwner && !/^\/(start|paysupport|terms)\b/.test(m.text || "")) await handleOwner(env, m);
        else await handleClient(env, m);
      } catch (e) { /* never make Telegram retry forever */ }
    }
    return new Response("ok");
  },
};
