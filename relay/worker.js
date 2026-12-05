// Telegram relay for @znyzhky_usa_eu_bot (Cloudflare Worker, free tier).
// Clients talk only to the bot; the owner receives every client message in the bot chat and answers by
// REPLYING to it. The owner's own Telegram account is never shown to clients.
// Every message the owner gets carries "#c<client chat id>" (and "#p<product id>" for product requests);
// a reply is routed by those tags.
//
// Product data: bot.py (GitHub Actions) POSTs {id: {url, title, store, price}} to /links (header X-Links-Key =
// LINKS_SECRET); stored in KV "LINKS" for 60 days. Deep links: /start o_<id> (buy-for-me), /start l_<id> (link).
//
// NOTHING IS PAID BEFORE THE OWNER CONFIRMS (owner decision 2026-12-05):
//   l_<id>: client asks for the link -> owner gets the request -> owner replies "/ok" -> client gets the Stars
//           invoice -> after payment the link is delivered automatically. Owner replies "/no" -> "not available".
//   o_<id>: client writes size + delivery data -> owner checks availability and sends payment details by reply.
//
// Env: TELEGRAM_BOT_TOKEN, OWNER_CHAT_ID, WEBHOOK_SECRET, LINKS_SECRET (secrets); KV binding LINKS.
// Routes: POST /webhook (Telegram), POST /links (bot.py), GET /setup?key=WEBHOOK_SECRET.

const LINK_STARS_DEFAULT = 120;  // ≈ 100 UAH for the buyer
const LEGACY = { "6pm": "https://www.6pm.com", zap: "https://www.zappos.com" };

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

async function product(env, pid) {
  if (!pid) return null;
  const legacy = pid.match(/^([a-z0-9]+)_(\d+)_(\d+)$/);
  if (legacy && LEGACY[legacy[1]]) {
    return { url: `${LEGACY[legacy[1]]}/product/${legacy[2]}/color/${legacy[3]}`, title: "товар", store: legacy[1] };
  }
  const v = await env.LINKS.get(pid);
  return v ? JSON.parse(v) : null;
}

// Live sizes straight from the store at the moment the client presses the button (owner decision 2026-12-05).
function sortSizes(a) {
  const n = (x) => { const m = String(x).match(/\d+(\.\d+)?/); return m ? parseFloat(m[0]) : 999; };
  const order = ["XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "3XL"];
  return a.sort((x, y) => (order.indexOf(x) >= 0 && order.indexOf(y) >= 0) ? order.indexOf(x) - order.indexOf(y) : n(x) - n(y));
}

async function liveSizes(p) {
  const r = await liveSizesRaw(p);
  return r ? sortSizes(r) : r;
}

async function liveSizesRaw(p) {
  try {
    if (p.one_size) return [];
    if (p.kind === "s") {  // Shopify: /products/<handle>.js
      const r = await fetch(p.url.split("?")[0] + ".js", { headers: { "user-agent": "Mozilla/5.0" } });
      const j = await r.json();
      const names = (j.options || []).map((o) => String(o.name || o).toLowerCase());
      const si = names.indexOf("size"), ci = names.indexOf("color");
      const out = [];
      for (const v of j.variants || []) {
        if (!v.available) continue;
        if (ci >= 0 && p.color && v.options[ci] !== p.color) continue;
        const size = si >= 0 ? v.options[si] : v.title;
        if (size && !out.includes(size)) out.push(size);
      }
      return out;
    }
    if (p.kind === "z" || /6pm\.com|zappos\.com/.test(p.url)) {  // 6pm / Zappos product page
      const cid = (p.url.match(/\/color\/(\d+)/) || [])[1];
      const html = await (await fetch(p.url, { headers: { "user-agent": "Mozilla/5.0", "accept-language": "en-US" } })).text();
      const re = new RegExp(`"colorId":"${cid}","countryOrUnit":"(\\w+)"[^{}]*?"onHand":(\\d+),"sizeLabel":"([^"]+)"[^{}]*?"stockId":"(\\d+)"`, "g");
      const by = new Map();
      let m;
      while ((m = re.exec(html))) {
        if (Number(m[2]) <= 0) continue;
        const e = by.get(m[4]) || {};
        e[m[1]] = m[3];
        by.set(m[4], e);
      }
      const out = [];
      for (const e of by.values()) {
        const label = e.EU && e.US ? `EU ${e.EU} / US ${e.US}` : e.US ? `US ${e.US}` : e.EU ? `EU ${e.EU}` : Object.values(e)[0];
        if (label && !out.includes(label)) out.push(label);
      }
      return out;
    }
  } catch (e) { /* fall back to the snapshot */ }
  return null;
}

function sizeKb(kind, pid, sizes) {
  const rows = [];
  for (let i = 0; i < sizes.length && i < 30; i += 3) {
    rows.push(sizes.slice(i, i + 3).map((sz, k) => ({ text: sz, callback_data: `sz:${kind}:${pid}:${i + k}` })));
  }
  return { inline_keyboard: rows };
}

async function notifyOwner(env, m, chat, kind, pid, p, size) {
  const tag = `#c${chat}`;
  const sizeLine = size ? `Розмір: ${size}\n` : "";
  if (kind === "l") {
    await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, disable_web_page_preview: true, text:
      `🔗 Запит на ПОСИЛАННЯ від ${who(m)} ${tag} #p${pid}\n${p.title || ""}\n${sizeLine}${p.url}\n\n` +
      "Кнопки нижче — швидкі відповіді (✅ Є → клієнт отримає рахунок у Stars). Або реплай текстом.",
      reply_markup: ownerKb(chat, pid, "l") });
  } else {
    await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, disable_web_page_preview: true, text:
      `🛒 Замовлення ПІД КЛЮЧ від ${who(m)} ${tag} #p${pid}\n${p.title || ""}\n${sizeLine}${p.url}\n` +
      (p.price ? `Ціна в каналі: ${p.price} грн\n` : "") +
      "\nКнопки нижче — швидкі відповіді; реквізити й інше — реплаєм текстом.",
      reply_markup: ownerKb(chat, pid, "o") });
  }
}

async function afterSize(env, m, chat, kind, pid, p, size) {
  const name = p.title ? `«${p.title}»` : "товар";
  const sz = size ? `, розмір ${size}` : "";
  if (kind === "l") {
    await tg(env, "sendMessage", { chat_id: chat, text:
      `Дякуємо! ${name}${sz} 🙌\n\nМенеджер підтвердить наявність, і тут з'явиться рахунок у Telegram Stars (≈100 грн, ` +
      "20% — на ЗСУ). Одразу після оплати бот надішле посилання на товар. Нічого не оплачуйте до підтвердження." });
  } else {
    await tg(env, "sendMessage", { chat_id: chat, text:
      `Дякуємо! ${name}${sz} 🙌\n\nНапишіть, будь ласка, одним повідомленням:\n• ім'я та прізвище\n• місто і номер ` +
      "відділення Нової пошти\n\nМенеджер підтвердить наявність і надішле реквізити для оплати тут. Нічого не оплачуйте " +
      "до підтвердження. Повернення чи обмін у іноземний магазин ви оформлюєте самостійно." });
  }
  await notifyOwner(env, m, chat, kind, pid, p, size);
}

async function handleSizeCallback(env, q) {
  const [, kind, pid, idx] = q.data.split(":");
  const p = await product(env, pid);
  const chat = q.message.chat.id;
  if (!p) return tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: "Товар не знайдено" });
  const sizes = (await liveSizes(p)) || p.sizes || [];
  const size = sizes[Number(idx)];
  await tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: size ? `Розмір ${size}` : "" });
  if (!size) {
    return tg(env, "sendMessage", { chat_id: chat, text: "😔 Цей розмір щойно закінчився. Натисніть кнопку під товаром ще раз, щоб побачити актуальні розміри." });
  }
  await afterSize(env, { from: q.from }, chat, kind, pid, p, size);
}

const HOWTO =
  "Як замовити: оформіть замовлення на сайті магазину на адресу свого складу в США — будь-яким зручним вам " +
  "сервісом доставки (форвардером). Якщо користуєтесь NP Shopping, їхня інструкція: https://npshopping.com/instructions";

// Payment for a link: Monobank jar (owner decision 2026-12-05), 20% of every payment goes to the Armed Forces.
// The owner checks the jar and presses "💳 Отримали → посилання"; the bot then sends the link.
const LINK_PRICE_UAH = 100;

async function sendJarRequest(env, chat, pid) {
  const p = await product(env, pid);
  if (!p) return "✗ товар не знайдено";
  if (!env.MONO_JAR) return "✗ не налаштовано банку (MONO_JAR)";
  const code = `${pid.slice(0, 6)}-${String(chat).slice(-4)}`;
  const url = `${env.MONO_JAR}${env.MONO_JAR.includes("?") ? "&" : "?"}a=${LINK_PRICE_UAH}&t=${encodeURIComponent(code)}`;
  const r = await tg(env, "sendMessage", { chat_id: chat, disable_web_page_preview: true, text:
    `✅ Наявність підтверджено: «${p.title || "товар"}».\n\nОплатіть ${LINK_PRICE_UAH} грн на банку Monobank:\n${url}\n` +
    `Код замовлення в коментарі: ${code}\n\n🇺🇦 20% від кожної оплати ми передаємо на ЗСУ.\n\n` +
    "Після оплати менеджер перевірить надходження і бот надішле вам посилання на товар." });
  await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, text:
    `💳 Клієнту #c${chat} #p${pid} надіслано банку (код ${code}, ${LINK_PRICE_UAH} грн). Коли гроші надійдуть — натисніть ` +
    "кнопку нижче.", reply_markup: { inline_keyboard: [[{ text: "💳 Отримали → посилання", callback_data: `lp:${chat}:${pid}` }]] } });
  return r.ok ? "✓ клієнту надіслано банку" : "✗ не надіслано";
}

async function sendPaidLink(env, chat, pid) {
  const p = await product(env, pid);
  if (!p) return "✗ товар не знайдено";
  const r = await tg(env, "sendMessage", { chat_id: chat, text: `✅ Дякуємо за оплату! Ось товар:\n${p.url}\n\n${HOWTO}` });
  return r.ok ? "✓ посилання надіслано клієнту (не забудьте 20% на ЗСУ)" : "✗ не надіслано";
}

async function sendLinkInvoice(env, chat, pid) {  // Telegram Stars (kept for later; not used now)
  const p = await product(env, pid);
  if (!p) return false;
  const title = p.title || "Товар зі знижкою";
  const stars = Number(env.LINK_STARS || LINK_STARS_DEFAULT);
  const r = await tg(env, "sendInvoice", {
    chat_id: chat, title: title.length > 32 ? title.slice(0, 31) + "…" : title,
    description: (`Наявність підтверджено. Пряме посилання на «${title}» в офіційному магазині + інструкція, як ` +
      "замовити з доставкою в Україну. 20% від оплати передаємо на ЗСУ 🇺🇦").slice(0, 255),
    payload: `l_${pid}`, currency: "XTR", prices: [{ label: "Посилання на товар", amount: stars }],
  });
  return r.ok;
}

async function deliverLink(env, m) {
  const pay = m.successful_payment;
  const pid = (pay.invoice_payload || "").replace(/^l_/, "");
  const p = await product(env, pid);
  const url = p ? p.url : "(посилання не знайдено — менеджер надішле його вручну)";
  await tg(env, "sendMessage", { chat_id: m.chat.id, text:
    `✅ Дякуємо за оплату! Ось товар:\n${url}\n\n${HOWTO}` });
  await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, disable_web_page_preview: true, text:
    `💰 Продано посилання (${pay.total_amount} ⭐) — ${who(m)} #c${m.chat.id}\n${url}\ncharge: ${pay.telegram_payment_charge_id}\n` +
    "Нагадування: 20% — на ЗСУ." });
}

const PAY_TERMS =
  "💳 Оплата і умови\n\n" +
  "• Спершу менеджер перевіряє наявність товару і вашого розміру. Нічого не оплачуйте до підтвердження.\n" +
  "• «Посилання — 100 грн» (Telegram Stars; 20% від кожної оплати передаємо на ЗСУ): після підтвердження наявності " +
  "ви отримуєте рахунок; одразу після оплати — " +
  "пряме посилання на товар в офіційному іноземному магазині та інструкцію, як його замовити. Це цифровий товар, " +
  "оплата за нього не повертається.\n" +
  "• «Під ключ»: менеджер підтверджує наявність і ціну, потім надсилає реквізити; ми замовляємо товар на ваше ім'я.\n" +
  "• Повернення чи обмін у іноземний магазин ви оформлюєте самостійно.";

async function handleClient(env, m) {
  if (m.successful_payment) return deliverLink(env, m);
  const chat = m.chat.id;
  const tag = `#c${chat}`;
  const text = m.text || "";
  if (/^\/(paysupport|terms)\b/.test(text)) {
    await tg(env, "sendMessage", { chat_id: chat, text: PAY_TERMS });
    await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, text: `ℹ️ ${who(m)} ${tag} відкрив(ла) /paysupport` });
    return;
  }
  const st = text.match(/^\/start(?:\s+([ol])_([A-Za-z0-9_-]+))?/);
  if (st) {
    const kind = st[1], pid = st[2];
    const p = pid ? await product(env, pid) : null;
    if (kind && p && p.sold) {
      await tg(env, "sendMessage", { chat_id: chat, text:
        `😔 На жаль, «${p.title || "цей товар"}» уже продано — його немає в наявності. Слідкуйте за каналом!` });
    } else if (kind && p) {
      const live = await liveSizes(p);
      const sizes = live || p.sizes || [];
      if (p.one_size || (live === null && !sizes.length)) {
        await afterSize(env, m, chat, kind, pid, p, p.one_size ? "One size" : "");
      } else if (!sizes.length) {
        await tg(env, "sendMessage", { chat_id: chat, text:
          `😔 На жаль, «${p.title || "цей товар"}» щойно розібрали — розмірів у наявності вже немає. Слідкуйте за каналом!` });
      } else {
        await tg(env, "sendMessage", { chat_id: chat, text:
          `«${p.title || "Товар"}»${p.color ? " (" + p.color + ")" : ""}\n\nОберіть свій розмір — показані лише ті, що ` +
          "зараз є в наявності на сайті магазину:", reply_markup: sizeKb(kind, pid, sizes) });
      }
    } else {
      await tg(env, "sendMessage", { chat_id: chat, text:
        "Вітаємо! Тут можна замовити товари з каналу «Брендові знижки: США та Європа». " +
        "Щоб замовити, натисніть кнопку під товаром у каналі." });
    }
    return;
  }
  // any other client message -> owner, tagged
  if (m.text) {
    await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, text: `💬 ${who(m)} ${tag}:\n${m.text}`,
      reply_markup: ownerKb(chat, null, "o") });
  } else {
    const r = await tg(env, "copyMessage", { chat_id: env.OWNER_CHAT_ID, from_chat_id: chat, message_id: m.message_id,
      caption: `💬 ${who(m)} ${tag}${m.caption ? ":\n" + m.caption : ""}` });
    if (!r.ok) {  // e.g. stickers cannot carry a caption
      await tg(env, "sendMessage", { chat_id: env.OWNER_CHAT_ID, text: `💬 ${who(m)} ${tag} надіслав(ла):` });
      await tg(env, "copyMessage", { chat_id: env.OWNER_CHAT_ID, from_chat_id: chat, message_id: m.message_id });
    }
  }
}

// Quick replies for the owner (inline buttons under every client request/message). Owner decision 2026-12-05.
const TEMPLATES = {
  wait: "⏳ Дякуємо! Перевіряємо наявність товару і вашого розміру — відповімо найближчим часом.",
  size: "📏 Уточніть, будь ласка, ваш розмір (US або EU), щоб ми перевірили наявність.",
  no: "😔 На жаль, цього товару або вашого розміру вже немає в наявності. Оплату не списано. " +
      "Слідкуйте за каналом — нові знижки з'являються щодня.",
  yes: "✅ Товар і ваш розмір є в наявності! Реквізити для оплати надішлемо наступним повідомленням.",
  paid: "✅ Оплату отримали, дякуємо! Замовлення оформлено, трек-номер надішлемо, щойно посилка вирушить.",
  time: "🚚 Доставка — 2–3 тижні до вашого відділення Нової пошти після оплати.",
  ret: "↩️ Повернення чи обмін у іноземний магазин ви оформлюєте самостійно.",
  thx: "🙏 Дякуємо за звернення!",
};
const LABELS = { ok: "✅ Є → рахунок (Stars)", yes: "✅ Є в наявності", no: "❌ Немає", wait: "⏳ Перевіряємо",
  size: "📏 Уточнити розмір", paid: "💳 Оплату отримали", time: "🚚 Терміни", ret: "↩️ Повернення", thx: "🙏 Дякуємо" };

function ownerKb(client, pid, kind) {
  const b = (a) => ({ text: LABELS[a], callback_data: `${a}:${client}:${pid || "-"}` });
  const first = kind === "l" && pid ? [b("ok"), b("no")] : [b("yes"), b("no")];
  return { inline_keyboard: [first, [b("wait"), b("size")], [b("paid"), b("time")], [b("ret"), b("thx")]] };
}

async function handleCallback(env, q) {
  if (String(q.from.id) !== String(env.OWNER_CHAT_ID)) {
    return tg(env, "answerCallbackQuery", { callback_query_id: q.id });
  }
  const [action, client, pid] = (q.data || "").split(":");
  let note;
  if (action === "ok") {  // owner 2026-12-05: Telegram Stars (jar flow kept in sendJarRequest, unused)
    note = (pid && pid !== "-" && await sendLinkInvoice(env, Number(client), pid)) ? "✓ рахунок у Stars надіслано" : "✗ товар не знайдено";
  } else if (action === "lp") {
    note = await sendPaidLink(env, Number(client), pid);
  } else if (TEMPLATES[action]) {
    const r = await tg(env, "sendMessage", { chat_id: Number(client), text: TEMPLATES[action] });
    note = r.ok ? `✓ надіслано: ${LABELS[action]}` : `✗ не надіслано: ${r.description || "помилка"}`;
  } else {
    note = "невідома дія";
  }
  await tg(env, "answerCallbackQuery", { callback_query_id: q.id, text: note });
  await tg(env, "sendMessage", { chat_id: q.message.chat.id, reply_to_message_id: q.message.message_id, text: note });
}

async function ack(env, m, text) {
  await tg(env, "sendMessage", { chat_id: m.chat.id, reply_to_message_id: m.message_id, text });
}

async function handleOwner(env, m) {
  const ref = m.reply_to_message;
  const src = ref ? (ref.text || ref.caption || "") : "";
  const text = (m.text || "").trim();
  if (ref && /^\/refund/.test(text)) {
    const c = src.match(/#c(\d+)[\s\S]*charge: (\S+)/);
    const r = c ? await tg(env, "refundStarPayment", { user_id: Number(c[1]), telegram_payment_charge_id: c[2] }) : { ok: false };
    return ack(env, m, r.ok ? "✓ Stars повернено" : "✗ не вдалося повернути");
  }
  const c = src.match(/#c(-?\d+)/);
  if (!c) {
    return ack(env, m, "Щоб відповісти клієнту, зробіть «Відповісти» (reply) на його повідомлення з позначкою #c…");
  }
  const client = Number(c[1]);
  const p = src.match(/#p([A-Za-z0-9_-]+)/);
  if (TEMPLATES[text.replace(/^\//, "")]) {  // e.g. reply "/wait" or "/time"
    const r = await tg(env, "sendMessage", { chat_id: client, text: TEMPLATES[text.replace(/^\//, "")] });
    return ack(env, m, r.ok ? "✓ надіслано клієнту" : "✗ не надіслано");
  }
  if (/^\/ok\b/i.test(text)) {
    if (!p) return ack(env, m, "✗ /ok працює лише як реплай на запит із позначкою #p (запит на посилання).");
    const ok = await sendLinkInvoice(env, client, p[1]);
    return ack(env, m, ok ? "✓ клієнту надіслано рахунок у Stars" : "✗ не вдалося: товар не знайдено");
  }
  if (/^\/no\b/i.test(text)) {
    await tg(env, "sendMessage", { chat_id: client, text:
      "На жаль, цього товару або вашого розміру вже немає в наявності 😔 Оплату не списано. " +
      "Слідкуйте за каналом — нові знижки з'являються щодня." });
    return ack(env, m, "✓ клієнту повідомлено, що товару немає");
  }
  // text goes out as a fresh bot message (no trace of the owner); media is copied anonymously
  const r = m.text
    ? await tg(env, "sendMessage", { chat_id: client, text: m.text })
    : await tg(env, "copyMessage", { chat_id: client, from_chat_id: m.chat.id, message_id: m.message_id });
  return ack(env, m, r.ok ? "✓ надіслано клієнту" : `✗ не надіслано: ${r.description || "помилка"}`);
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
        allowed_updates: ["message", "pre_checkout_query", "callback_query"], drop_pending_updates: true });
      return new Response(JSON.stringify({ ok: r.ok, description: r.description }), { headers: { "content-type": "application/json" } });
    }
    if (url.pathname === "/links" && req.method === "POST") {
      if (!env.LINKS_SECRET || req.headers.get("X-Links-Key") !== env.LINKS_SECRET) return new Response("no", { status: 403 });
      const items = await req.json();
      let n = 0;
      for (const [id, v] of Object.entries(items || {})) {
        if (!/^[A-Za-z0-9_-]{4,40}$/.test(id) || !v || !/^https:\/\//.test(v.url || "")) continue;
        if (v.sold) {  // bot.py found it sold out: keep the record, flag it
          const old = await env.LINKS.get(id);
          const rec = old ? JSON.parse(old) : { url: v.url, title: v.title || "" };
          rec.sold = true;
          await env.LINKS.put(id, JSON.stringify(rec), { expirationTtl: 60 * 86400 });
          n++;
          continue;
        }
        await env.LINKS.put(id, JSON.stringify({ url: v.url, title: v.title || "", store: v.store || "", price: v.price || 0,
          kind: v.kind || "", color: v.color || "", one_size: !!v.one_size, sizes: (v.sizes || []).slice(0, 30) }),
          { expirationTtl: 60 * 86400 });
        n++;
      }
      return new Response(JSON.stringify({ ok: true, stored: n }), { headers: { "content-type": "application/json" } });
    }
    if (url.pathname !== "/webhook" || req.method !== "POST"
        || req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
      return new Response("ok");
    }
    const upd = await req.json();
    if (upd.callback_query) {
      try {
        if ((upd.callback_query.data || "").startsWith("sz:")) await handleSizeCallback(env, upd.callback_query);
        else await handleCallback(env, upd.callback_query);
      } catch (e) { /* ignore */ }
      return new Response("ok");
    }
    if (upd.pre_checkout_query) {  // invoices are sent only after the owner's /ok
      await tg(env, "answerPreCheckoutQuery", { pre_checkout_query_id: upd.pre_checkout_query.id, ok: true });
      return new Response("ok");
    }
    const m = upd.message;
    if (m && m.chat && m.chat.type === "private") {
      try {
        const isOwner = String(m.chat.id) === String(env.OWNER_CHAT_ID);
        // the owner pressing a button sees exactly what a client sees (preview / self-test)
        if (isOwner && !/^\/(start|paysupport|terms)\b/.test(m.text || "") && !m.successful_payment) await handleOwner(env, m);
        else await handleClient(env, m);
      } catch (e) { /* never make Telegram retry forever */ }
    }
    return new Response("ok");
  },
};
