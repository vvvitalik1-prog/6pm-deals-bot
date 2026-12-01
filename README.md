# 6pm → Ukraine deals bot

Hourly GitHub Action: finds discounted items on 6pm.com, looks up the same model in Ukraine (Prom.ua, Rozetka),
prices the offer and posts the most profitable one to a Telegram channel. The owner gets a private message with the
6pm link and the cost breakdown. Logic and all knobs: `bot.py` (CONFIG).

Pricing: cost = (6pm price + delivery estimate) in UAH + import VAT/duty (conservative 2026 rules);
offer = max(cost × 1.5, Ukrainian lowest in-stock price − 40%), posted only if it is ≤ 90% of the Ukrainian price.

Setup (GitHub → Settings → Secrets and variables → Actions):
- Secret `TELEGRAM_BOT_TOKEN` — from @BotFather; add the bot as an admin of the channel.
- Variable `TELEGRAM_CHANNEL` — e.g. `@my_deals_channel`.
- Variable `OWNER_CHAT_ID` — your chat id (message @userinfobot), for private source links.
- Variable `CONTACT` — how buyers order, e.g. `@my_username`.
Test: Actions → 6pm deals → Run workflow with dry_run = 1.
