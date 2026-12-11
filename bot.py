#!/usr/bin/env python3
"""Deals bot: discounted items from US stores → "buy-for-me" offers in a Telegram channel (Ukraine).

Business model (owner decision 2026-12-01): the channel shows the client's full price in UAH (goods + NP Shopping
delivery + taxes + owner commission max(10%, 400 UAH)); the client pre-pays, the owner orders as a guest and ships
via NP Shopping. The "Замовити" button opens a chat with CONTACT. Posts prefer items with a proven saving vs the
lowest Ukrainian price; otherwise big US discounts on models that sell well in Ukraine.
The older resale pricing (price_offer, min_margin) is kept for reference but not used for posting.

Every run (hourly via GitHub Actions):
  1. Collects discounted items from SOURCES (pluggable): 6pm.com (USA) and Modivo.ua (ships from Poland/EU);
     both are imports, so delivery and Ukrainian import taxes are always included in the cost.
  2. Finds the same item on the Ukrainian market (Prom.ua, Rozetka): by manufacturer code when the source gives
     one, otherwise by brand + every word of the model name. Takes the lowest in-stock Ukrainian price.
  3. Prices the offer:
        cost  = item price + delivery + import taxes (imported only)              — all in UAH
        floor = cost × (1 + MIN_MARGIN)                                             — minimum profit 50%
        offer = max(floor, Ukrainian price × (1 − UA_DISCOUNT))                    — the higher one
     Qualifies only if offer <= Ukrainian price × MAX_RATIO_TO_UA (the buyer still saves).
  4. Posts up to one item per SLOT ("sized": shoes/clothing; "one_size": bags, accessories, eyewear...),
     each the most profitable qualifying item not posted before. The owner gets a private message per post with
     the supplier link and the cost breakdown.

Environment: TELEGRAM_BOT_TOKEN (secret), TELEGRAM_CHANNEL, OWNER_CHAT_ID, CONTACT, DRY_RUN=1.
Adding a source: write `def <name>_items()` returning item dicts (see `make_item`) and an optional
`<name>_enrich(item)`, then register it in SOURCES.
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CONFIG = {
    "slots": ["sized", "one_size"],
    "posts_per_run": 5,
    "loud_hour_utc": 10,                      # the first post after 10:00 UTC (12:00 Kyiv) rings once a day
    "recheck_days": 21,                       # re-check availability of posts younger than this
    "recheck_every_h": 6,
    "recheck_per_run": 40,
    "max_per_store": 2,
    "link_price_uah": 100,                    # shown on the button; charged as LINK_STARS in the relay
    "min_minutes_between_runs": 50,                       # owner decision 2026-12-01
    "max_per_slot": {"sized": 5, "one_size": 2},
    # BUY-FOR-ME service (owner decision 2026-12-01): the channel shows the full price in UAH, the client
    # pre-pays 100%, the owner orders as a guest and ships via NP Shopping to the client.
    "service_sources": ["6pm", "Zappos", "Shopify", "Kasta"],  # Modivo excluded: Ukrainians can order there directly
    # US brand stores on Shopify with an open product feed (tested 2026-12-05, all USD)
    "shopify_stores": {"Steve Madden": "www.stevemadden.com", "Reebok": "www.reebok.com",
                       "Champion": "www.champion.com", "Herschel": "herschel.com", "KEEN": "www.keenfootwear.com",
                       "Superga": "www.superga-usa.com", "Sperry": "www.sperry.com", "Cole Haan": "www.colehaan.com",
                       "Rockport": "www.rockport.com", "Dolce Vita": "www.dolcevita.com",
                       "Frye": "www.thefryecompany.com", "Vince Camuto": "www.vincecamuto.com",
                       "Allbirds": "www.allbirds.com"},
    "shopify_pages": 3,
    # Ukrainian stores (owner decision 2026-12-05): posted honestly as Ukrainian, bought by the client directly via a
    # partner link (affiliate template from env AFF_<STORE>, e.g. "https://ad.admitad.com/g/XXXX/?ulp={url}").
    "kasta_queries": ["ugg", "timberland", "new balance", "puma", "adidas", "nike", "tommy hilfiger", "calvin klein",
                      "guess", "michael kors", "levis", "columbia", "the north face", "skechers", "crocs", "vans",
                      "converse", "dr. martens", "birkenstock", "lacoste", "hoka", "asics", "reebok", "under armour"],
    "kasta_min_discount": 0.40,
    "kasta_min_price_uah": 800,
    "relay_url": "https://deals-bot-relay.zndeals.workers.dev",
    "commission_pct": 0.10,                   # owner fee, % of goods value
    "commission_min_uah": 400,
    "fx_buffer": 0.02,                        # card FX vs NBU rate
    "shipping_buffer": 0.15,                  # weight is only estimated before the warehouse weighs it
    "np_registration_usd": 1.0,               # NP Shopping auto-registration fee
    # store's own US shipping to the NP Shopping warehouse (Delaware: no sales tax). 6pm charged $3.95 on a
    # $58.50 order (owner's order 2026-12-05); Shopify brand stores usually charge ~$5-8 under their free threshold.
    "store_shipping_usd": {"6pm": 3.95, "Zappos": 0.0, "Shopify": 7.0},
    "np_domestic_uah": 0,                     # NP Shopping tariff already includes delivery to a branch
    "min_saving_vs_ua": 0.25,                 # vs an official Ukrainian store: client saves >= 25% ...
    "min_saving_uah": 1500,                   # ... and at least this many UAH
    "photos_per_post": 5,
    "ua_reference": ["Kasta"],                # official retail references (Prom = resellers, not used for posts)
    "min_discount_no_ua": 0.40,               # without a Ukrainian price: US discount >= 40%, hot + in season
    # seasonality (by UTC month): in-season words get priority, off-season words are skipped
    "season": {
        "winter": {"months": [11, 12, 1, 2], "in": ["boot", "ugg", "tasman", "tazz", "lowmel", "moon boot", "puffer",
                   "nuptse", "jacket", "coat", "parka", "down", "fleece", "beanie", "scarf", "glove", "mitten", "sorel",
                   "caribou", "explorer", "bugaboot", "sherpa", "shearling", "hoodie", "sweater", "6 inch", "hiker",
                   "1460", "jadon", "cozy", "slipper", "classic"],
                   "off": ["sandal", "slide", "flip", "swim", "short", "tank", "espadrille", "goldenstar", "arizona",
                           "hurricane", "bikini", "sunglass", "mule", "woven", "straw", "raffia", "crochet", "perforated",
                           "mesh", "linen", "canvas tote", "beach"]},
        "spring": {"months": [3, 4, 5], "in": ["sneaker", "574", "530", "9060", "2002r", "327", "old skool", "chuck",
                   "clifton", "cloud", "jacket", "windbreaker", "rain"], "off": ["puffer", "parka", "mitten", "beanie"]},
        "summer": {"months": [6, 7, 8], "in": ["sandal", "slide", "arizona", "hurricane", "sunglass", "short", "tee",
                   "sneaker", "goldenstar"], "off": ["puffer", "parka", "boot", "beanie", "scarf", "mitten", "fleece"]},
        "autumn": {"months": [9, 10], "in": ["boot", "jacket", "hoodie", "sneaker", "6 inch", "1460", "fleece"],
                   "off": ["sandal", "slide", "flip", "swim", "tank", "bikini"]},
    },
    "max_enrich": 40,
    "repost_after_days": 10,                  # the same product may come back after this many days
    "excluded_stores": ["amazon", "ebay"],    # owner decision: never use these as suppliers
    "min_margin": 0.40,                        # owner decision 2026-12-01 (was 0.50)
    "min_margin_by_source": {},               # per-source override, e.g. {"Modivo": 0.30}
    # Models that sell well and are expensive in Ukraine: searched on 6pm/Zappos first (best match rate).
    "hot_queries": ["ugg classic mini", "ugg classic ultra mini", "ugg tasman", "ugg tazz", "ugg classic short",
                    "ugg lowmel", "ugg goldenstar", "timberland 6 inch premium", "timberland euro hiker",
                    "new balance 574", "new balance 9060", "new balance 530", "new balance 2002r", "new balance 327",
                    "hoka clifton", "hoka bondi", "hoka speedgoat", "on cloud", "on cloudmonster", "vans old skool",
                    "vans knu skool", "converse chuck 70", "moon boot icon", "dr. martens 1460", "dr. martens jadon",
                    "birkenstock arizona", "birkenstock boston", "crocs classic clog", "salomon xt-6",
                    "salomon speedcross", "asics gel-kayano", "asics gel-1130", "saucony shadow", "sorel caribou",
                    "sorel explorer", "the north face nuptse", "columbia bugaboot", "michael kors jet set",
                    "coach tabby", "ray-ban wayfarer", "ray-ban aviator", "steve madden", "teva hurricane",
                    "michael kors crossbody", "michael kors tote", "coach crossbody", "kate spade crossbody",
                    "tory burch crossbody", "herschel backpack", "fjallraven kanken", "the north face backpack",
                    "ugg scarf", "ugg beanie", "oakley sunglasses", "fossil watch", "longchamp le pliage"],
    "hot_pages_per_query": 2,
    "min_discount_any": 0.40,                 # owner 2026-12-05: no seasonality, focus on cheap: US discount >= 40%
    "ua_discount": 0.40,
    "max_ratio_to_ua": 0.90,
    "max_lookups": 50,                         # Ukrainian price lookups per run (cached 24h)
    "lookup_delay_s": 4.0,
    # imported goods (6pm)
    "shipping_usd_per_kg": 12.0,
    "shipping_usd_fixed": 3.0,
    "weight_kg": {"Shoes": 1.6, "Boots": 2.2, "Clothing": 0.6, "Bags": 1.0, "Accessories": 0.4,
                  "Eyewear": 0.3, "Jewelry": 0.2, "Watches": 0.4, "default": 1.0},
    # Ukraine import taxes. Now: parcels up to EUR 150 are tax-free; above it 10% duty + 20% VAT on the excess.
    # Laws 5025-IX/5026-IX (Oct 2026): VAT 20% on the full value of marketplace parcels starts not earlier than
    # 2027-07-01 (exact date set by the Cabinet). From "vat_full_value_from" the bot switches automatically.
    # Goods value includes delivery here (conservative).
    "duty_free_eur": 150.0, "duty_rate": 0.10, "vat_rate": 0.20, "vat_full_value_from": "2027-07-01",
    "skip_over_duty_limit": False,
    # flat delivery per source (UAH) for sources that ship to Ukraine themselves; others use the per-kg forwarder
    "flat_shipping_uah": {"Modivo": 150.0},
    # domestic sources (none yet; e.g. a Ukrainian store): delivery inside Ukraine, no import taxes
    "domestic_shipping_uah": 120.0,
    # 6pm
    "sixpm_pages": 8,
    "sixpm_min_price_usd": 30,
    # Modivo discount listings (robots.txt allows the discount filter)
    "modivo_urls": [
        "https://modivo.ua/c/zhinky/discount:~r-5-99",
        "https://modivo.ua/c/choloviky/discount:~r-5-99",
        "https://modivo.ua/c/zhinky/vzuttya/discount:~r-5-99",
        "https://modivo.ua/c/zhinky/aksesuary/discount:~r-5-99",
        "https://modivo.ua/c/choloviky/aksesuary/discount:~r-5-99",
    ],
    "modivo_min_price_uah": 1200,
    # brands that sell in Ukraine (6pm items from other brands almost never match); edit freely
    "brands_ua": ["vans", "new balance", "converse", "timberland", "dr. martens", "ugg", "columbia",
                  "the north face", "salomon", "crocs", "teva", "birkenstock", "skechers", "clarks", "levi's",
                  "calvin klein", "tommy hilfiger", "michael kors", "michael michael kors", "steve madden", "moon boot",
                  "hoka", "asics", "saucony", "merrell", "keen", "puma", "adidas", "nike", "reebok", "under armour",
                  "lacoste", "guess", "dkny", "polo ralph lauren", "lauren ralph lauren", "ecco", "geox", "sorel",
                  "on", "brooks", "mizuno", "fila", "champion", "carhartt", "patagonia", "marmot", "helly hansen",
                  "oakley", "ray-ban", "fossil", "coach", "kate spade new york", "tory burch", "allsaints",
                  "superga", "cole haan", "frye", "rockport", "sperry", "native shoes", "havaianas", "lee", "wrangler",
                  "stuart weitzman", "sam edelman", "dolce vita", "vince", "veronica beard", "paige", "ag", "madewell",
                  "eileen fisher", "marc fisher ltd", "naturalizer", "franco sarto", "free people", "seychelles",
                  "johnston & murphy", "tommy bahama", "joe's jeans", "nydj", "splendid", "sanctuary",
                  "herschel supply co.", "fjallraven", "longchamp", "furla", "vera bradley", "anne klein", "casio",
                  "timex", "citizen", "seiko", "bulova", "maui jim", "costa", "smith optics", "prada", "gucci"],
    "state_file": os.environ.get("STATE_FILE", "state/posted.json"),
}
ONE_SIZE_TYPES = {"Bags", "Accessories", "Eyewear", "Jewelry", "Watches", "Beauty", "Home"}
ONE_SIZE_WORDS_UA = ("сумк", "рюкзак", "гаманец", "гаманц", "окуляр", "годинник", "ремін", "ремен", "шарф", "хустк",
                     "біжутер", "брелок", "косметичк", "клатч", "шопер", "парасол", "чохол")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")
STOP_WORDS = {"the", "and", "for", "with", "womens", "mens", "women", "men", "kids", "unisex", "leather", "suede"}


# ---------------- helpers ----------------
def get(url, as_json=False, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json,text/html",
                                               "Accept-Language": "uk,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode("utf-8", errors="ignore")
    return json.loads(body) if as_json else body


def money(s):
    return float(re.sub(r"[^\d.]", "", str(s or "0").replace(" ", "").replace(" ", "")) or 0)


def norm(s):
    return " " + re.sub(r"[^a-z0-9]+", " ", (s or "").lower()) + " "


def tokens(text):
    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(t) >= 2 and t not in STOP_WORDS]


def dedupe_key(item):
    """Same product can come from 6pm and Zappos with different ids: dedupe by brand + model + colour."""
    return re.sub(r"[^a-z0-9]+", " ", f"{item['brand']} {item['name']} {item.get('color') or ''}".lower()).strip()


def make_item(**kw):
    """Common item shape for every source."""
    base = {"source": "", "id": "", "brand": "", "name": "", "code": "", "price": 0.0, "currency": "UAH",
            "original": 0.0, "url": "", "image": None, "sizes": None, "slot": None, "type": "default",
            "color": "", "imported": False, "hot": False}
    base.update(kw)
    return base


# ---------------- source: 6pm (USA, imported) ----------------
def _initial_state(page):
    i = page.find("window.__INITIAL_STATE__")
    if i < 0:
        return None
    return json.JSONDecoder().raw_decode(page[page.find("{", i):])[0]


def zappos_platform_items(source, base):
    """6pm and Zappos run on the same platform (same listing/product JSON).
    First: discounted results for HOT models (sell well in Ukraine), then the biggest-discount listing."""
    seen, items, brands = set(), [], set(CONFIG["brands_ua"])
    urls = [(f"{base}/search?term={urllib.parse.quote(q)}&s=percentOff/desc&p={pg}", True)
            for q in CONFIG["hot_queries"] for pg in range(CONFIG["hot_pages_per_query"])]
    urls += [(f"{base}/null/.zso?s=percentOff/desc&p={page}", False) for page in range(CONFIG["sixpm_pages"])]
    for url, hot in urls:
        try:
            st = _initial_state(get(url))
        except Exception as e:
            print(f"6pm listing failed {url}: {e}", file=sys.stderr)
            continue
        for p in ((st or {}).get("products") or {}).get("list") or []:
            pid = str(p.get("productId") or "")
            price = money(p.get("price"))
            if not pid or pid in seen or price < CONFIG["sixpm_min_price_usd"]:
                continue
            if (p.get("brandName") or "").lower() not in brands:
                continue
            if hot and money(p.get("originalPrice")) <= price * 1.05:
                continue  # hot model but not on sale
            seen.add(pid)
            items.append(make_item(source=source, id=f"{source.lower()}:{pid}", brand=html.unescape(p.get("brandName", "")),
                                   name=html.unescape(p.get("productName", "")).replace("™", "").replace("®", ""), price=price, currency="USD",
                                   original=money(p.get("originalPrice")), imported=True,
                                   url=base + (p.get("productUrl") or ""), hot=hot))
        time.sleep(0.7)
    return items


def sixpm_items():
    return zappos_platform_items("6pm", "https://www.6pm.com")


def zappos_items():
    return zappos_platform_items("Zappos", "https://www.zappos.com")


def pretty_size(size, width):
    size = re.sub(r"\s*(Little Kid|Big Kid|Toddler|Infant|Youth)\b", "", str(size or "")).strip()
    m = re.match(r"(EU|UK) (\d+(?:\.\d)?)\s*\(US (?:Women's|Men's|Unisex)?\s*([\d.]+)\)", size)
    if m:
        size = f"{m.group(1)} {m.group(2)} / US {m.group(3)}"
    w = str(width or "")
    if w and not re.search(r"medium|^m$|one size|^b$|^d$|regular|^w$|wide", w.lower()):
        size += f" ({w})"  # wide fits are listed once under the base size
    return size


def size_key(s):
    m = re.search(r"\d+(?:\.\d)?", s)
    order = ["XXS", "XS", "S", "M", "L", "XL", "2XL", "XXL", "3XL"]
    return (0, float(m.group(0)), s) if m and not s.endswith("XL") else (1, order.index(s) if s in order else 99, s)


def sixpm_enrich(item):
    st = _initial_state(get(item["url"]))
    d = ((st or {}).get("product") or {}).get("detail") or {}
    color_id = item["url"].rstrip("/").split("/")[-1]
    styles = d.get("styles") or [{}]
    style = next((s for s in styles if str(s.get("colorId", "")) == color_id), styles[0])
    stocks = [x for x in style.get("stocks") or [] if int(x.get("onHand") or 0) > 0]
    sizes = sorted({pretty_size(x.get("size"), x.get("width")) for x in stocks}, key=size_key)
    ptype = d.get("defaultProductType") or "default"
    one_size = ptype in ONE_SIZE_TYPES or (stocks and all(re.search(r"one size|^os$|^o/s", str(x.get("size")).lower())
                                                           for x in stocks))
    order = {"PAIR": 0, "LEFT": 1, "RGHT": 2, "FRNT": 3, "BACK": 4, "TOPP": 5, "BOTT": 6}
    imgs = sorted((i for i in style.get("images") or [] if isinstance(i, dict) and i.get("imageId")),
                  key=lambda i: order.get(i.get("type"), 9))
    item["images"] = [f"https://m.media-amazon.com/images/I/{i['imageId']}._AC_SR1000,1000_.jpg" for i in imgs]
    g = {x.lower() for x in d.get("genders") or []}
    item["gender"] = ("unisex" if {"women", "men"} <= g else "women" if "women" in g else "men" if "men" in g
                      else "kids" if g & {"girls", "boys", "kids"} else "")
    item.update(type=ptype, color=style.get("color") or "", sizes=sizes, image=d.get("defaultImageUrl"),
                slot="one_size" if one_size else "sized")
    return bool(sizes)  # nothing in stock -> skip


# ---------------- source: Modivo.ua (ships from Poland/EU: import taxes apply) ----------------
CODE_RE = re.compile(r"\b(?=[a-z0-9-]*\d)(?=[a-z0-9-]*[a-z])[a-z0-9]{2,}(?:-[a-z0-9]{1,4})?\b")


def modivo_code(slug, brand):
    """Manufacturer code from a Modivo URL slug, e.g. hunter-...-harw0001252-chornii-... -> harw0001252."""
    words = slug.split("-")
    bwords = set(re.findall(r"[a-z0-9]+", brand.lower()))
    for i, w in enumerate(words):
        if w in bwords:
            continue
        if re.search(r"\d", w) and re.search(r"[a-z]", w) and len(w) >= 4:
            nxt = words[i + 1] if i + 1 < len(words) else ""
            return w + ("-" + nxt if re.fullmatch(r"\d{1,3}", nxt) else "")
        if re.fullmatch(r"\d{5,}", w) and i + 1 < len(words) and not re.fullmatch(r"\d{10,}", w):
            return w
    return ""


def modivo_items():
    items, seen = [], set()
    for url in CONFIG["modivo_urls"]:
        try:
            page = get(url)
        except Exception as e:
            print(f"Modivo listing failed {url}: {e}", file=sys.stderr)
            continue
        for tile in re.findall(r'<li data-product-card="\d+".*?</li>', page, re.S):
            href = (re.findall(r'href="(/p/[^"]+)"', tile) or [""])[0]
            if not href or href in seen:
                continue
            seen.add(href)
            text = [html.unescape(t).strip() for t in re.findall(r">([^<>]+)<", tile)]
            text = [t for t in text if t and t not in ("грн",)]
            prices = [money(t) for t in text if re.fullmatch(r"[\d\s ]+(,\d+)?", t)]
            # tile text order: [badges..., -NN%, Brand, "Type · Colour", price(s)]
            ti = next((k for k, t in enumerate(text) if "·" in t), None)
            if not ti:
                continue
            brand, title = text[ti - 1], text[ti]
            if re.fullmatch(r"-\d+%", brand):
                continue
            price = min(prices) if prices else 0
            if price < CONFIG["modivo_min_price_uah"]:
                continue
            slug = href.split("/p/")[-1]
            code = modivo_code(slug, brand)
            ptype, _, color = title.partition("·")
            one_size = any(w in ptype.lower() for w in ONE_SIZE_WORDS_UA) or "aksesuary" in url or "sumky" in url
            img = (re.findall(r'(https://img\.modivo\.cloud/[^" ]+)', tile) or [None])[0]
            items.append(make_item(source="Modivo", id=f"modivo:{slug[-13:]}", brand=brand, name=ptype.strip(),
                                   code=code, price=price, currency="UAH", imported=True, url="https://modivo.ua" + href,
                                   image=img, color=color.strip(), slot="one_size" if one_size else "sized",
                                   type="Accessories" if one_size else "default",
                                   sizes=["One size"] if one_size else None))
        time.sleep(1)
    return [i for i in items if i["code"]]  # without a manufacturer code the match is unreliable


def modivo_enrich(item):
    if item["slot"] == "one_size":
        return True
    try:
        page = get(item["url"])
        sizes = sorted(set(re.findall(r'"size(?:Label|Name)?":"([^"]{1,8})"', page)))[:20]
        item["sizes"] = sizes or None
    except Exception:
        pass
    return True


BAG_WORDS = ("bag", "backpack", "tote", "duffel", "wallet", "pack", "pouch", "crossbody", "hat", "cap", "beanie",
             "sock", "belt", "scarf", "glove", "sunglass", "keychain", "case")


def shopify_items():
    """Discounted, in-stock products from US brand stores on Shopify (public /products.json feed)."""
    items = []
    for store, domain in CONFIG["shopify_stores"].items():
        prods = []
        for base in (f"https://{domain}/collections/sale/products.json", f"https://{domain}/products.json"):
            got = []
            for page in range(1, CONFIG["shopify_pages"] + 1):
                batch = None
                for attempt in range(3):  # Shopify rate-limits bursts (HTTP 429)
                    try:
                        batch = get(f"{base}?limit=250&page={page}", True).get("products") or []
                        break
                    except urllib.error.HTTPError as e:
                        if e.code != 429:
                            break
                        time.sleep(15 * (attempt + 1))
                    except Exception:
                        break
                if batch is None:
                    break
                got += batch
                if len(batch) < 250:
                    break
                time.sleep(2)
            if got:
                prods = got
                break
        for p in prods:
            avail = [v for v in p.get("variants") or [] if v.get("available")]
            if not avail:
                continue
            price = min(float(v["price"]) for v in avail)
            orig = max(float(v.get("compare_at_price") or 0) for v in avail)
            if orig <= price or price < 20:
                continue
            opts = [o.get("name", "").lower() for o in p.get("options") or []]
            def opt(v, name):
                return v.get(f"option{opts.index(name) + 1}") if name in opts else None
            # one post = one colour: the colour of the cheapest available variant, with its sizes and price
            cheapest = min(avail, key=lambda v: float(v["price"]))
            colour = opt(cheapest, "color")
            if colour:
                avail = [v for v in avail if opt(v, "color") == colour]
                price = min(float(v["price"]) for v in avail)
                orig = max(float(v.get("compare_at_price") or 0) for v in avail)
                if orig <= price:
                    continue
            sizes = sorted({opt(v, "size") for v in avail if opt(v, "size")}, key=size_key)
            colors = [colour] if colour else []
            ptype = (p.get("product_type") or "").strip()
            text = f"{p.get('title', '')} {ptype}".lower()
            one_size = not sizes or any(w in text for w in BAG_WORDS)
            tags = " ".join(p.get("tags") or []).lower() + " " + p.get("title", "").lower()
            gender = ("women" if re.search(r"\bwom[ae]n", tags) and not re.search(r"\bmen'?s?\b", tags)
                      else "men" if re.search(r"\bmen'?s?\b", tags) and "women" not in tags else "")
            kind = ("Bags" if one_size else "Boots" if "boot" in text else
                    "Clothing" if any(w in text for w in ("shirt", "hoodie", "jacket", "pant", "short", "dress",
                                                          "sweat", "tee", "jogger", "legging", "coat")) else "Shoes")
            title = re.sub(r"\s+-\s+[^-]*$", "", p.get("title", "")) if colors else p.get("title", "")
            items.append(make_item(source="Shopify", store=store, id=f"shop:{domain}:{p.get('id')}", brand=store,
                                   name=html.unescape(title).replace("™", "").replace("®", ""), price=price,
                                   currency="USD", original=orig, imported=True, type=kind,
                                   url=f"https://{domain}/products/{p.get('handle')}",
                                   images=[i.get("src") for i in (p.get("images") or [])[:CONFIG["photos_per_post"]]],
                                   image=((p.get("images") or [{}])[0]).get("src"),
                                   sizes=["One size"] if one_size else sizes, color=colors[0] if colors else "",
                                   slot="one_size" if one_size else "sized", gender=gender))
        time.sleep(2)
    return items


def kasta_items():
    """Kasta.ua search results per brand: current price, old price, in-stock sizes, photo (Ukrainian store)."""
    items, seen = [], set()
    for q in CONFIG["kasta_queries"]:
        try:
            page = get(f"https://kasta.ua/uk/search/?q={urllib.parse.quote(q)}")
        except Exception as e:
            print(f"Kasta {q} failed: {e}", file=sys.stderr)
            continue
        tiles = {}
        for chunk in page.split('href="/uk/product/')[1:]:
            pid = chunk.split('"', 1)[0].strip("/")
            t = tiles.setdefault(pid, {"img": None, "title": None, "prices": [], "sizes": []})
            head = chunk[:6000]
            img = re.search(r'https://cdn\.kasta\.ua/image/\d+/[^" ]+?\.(?:jpeg|jpg|png|webp)', head)
            if img and not t["img"]:
                t["img"] = img.group(0).replace("/image/345/", "/image/1035/")
            ttl = re.search(r'title="([^"]{8,200})"', head)
            if ttl and not t["title"]:
                t["title"] = html.unescape(ttl.group(1))
            text = html.unescape(re.sub(r"<[^>]+>", " | ", head))
            if "Оберіть розмір" in text and not t["prices"]:
                part = text.split("Оберіть розмір:", 1)[1]
                t["prices"] = [money(x) for x in re.findall(r"([\d\u202f\u00a0 ]{3,})\s*₴", part)][:3]
                t["sizes"] = re.findall(r'class="button button--white size_item[^"]*"[^>]*>([^<]+)<', head)
        for pid, t in tiles.items():
            if pid in seen or not t["title"] or len(t["prices"]) < 2 or not t["sizes"] and "сумк" not in t["title"].lower():
                continue
            price, old = t["prices"][0], t["prices"][1]
            if old <= price or price < CONFIG["kasta_min_price_uah"] or 1 - price / old < CONFIG["kasta_min_discount"]:
                continue
            title = re.sub(r"\s*\(\d+\)\s*$", "", t["title"].split("|")[0]).strip()
            title = re.sub(r"\b(\w[\w'.-]*)(\s+\1\b)+", r"\1", title, flags=re.I)  # "Timberland Timberland"
            brand = next((b for b in CONFIG["brands_ua"] + [q] if f" {b} " in f" {title.lower()} "), q).title()
            if q.split()[0] not in title.lower():
                continue  # search noise
            seen.add(pid)
            one = "сумк" in title.lower() or "рюкзак" in title.lower()
            items.append(make_item(source="Kasta", store="Kasta", id=f"kasta:{pid}", brand=brand, name=title,
                                   price=price, original=old, currency="UAH", imported=False, domestic=True,
                                   url=f"https://kasta.ua/uk/product/{pid}/", image=t["img"],
                                   images=[t["img"]] if t["img"] else [],
                                   sizes=["One size"] if one else [x.strip() for x in t["sizes"]],
                                   slot="one_size" if one else "sized", type="Accessories" if one else "Shoes"))
        time.sleep(1.5)
    return items


SOURCES = {"6pm": (sixpm_items, sixpm_enrich), "Zappos": (zappos_items, sixpm_enrich),
           # "Kasta": (kasta_items, lambda item: True),  # off (owner 2026-12-05): a free ad for Kasta; code kept
           "Shopify": (shopify_items, lambda item: True),
           # "Modivo": (modivo_items, modivo_enrich),  # off: ships from Poland, Ukrainians order it directly
           }


# ---------------- Ukrainian market prices ----------------
FAKE_WORDS = ("під ", "по типу", "типу ", "репліка", "реплика", "копія", "копия", "аналог", "люкс", "lux", "premium copy",
              "1:1", "в стилі", "в стиле", "як ugg", "якість топ")
KIDS_WORDS = ("дитяч", "детск", "для хлопчика", "для дівчинки", "kids", "toddler", "infant")


def title_matches(title, item):
    low = (title or "").lower()
    if any(w in low for w in FAKE_WORDS):
        return False
    is_kids = bool(re.search(r"kid|toddler|infant|youth", item["name"].lower()))
    if is_kids != any(w in low for w in KIDS_WORDS):
        return False  # kids item must match a kids listing and vice versa
    t = norm(title)
    if item["code"]:
        # code must appear as its own token(s) and the brand's main word must be in the title
        code_t = " " + " ".join(re.findall(r"[a-z0-9]+", item["code"].lower())) + " "
        main_brand = max(re.findall(r"[a-z0-9]+", item["brand"].lower()) or [""], key=len)
        return code_t in t and bool(main_brand) and f" {main_brand} " in t
    b = norm(item["brand"]).strip()
    return bool(b) and f" {b} " in t and all(f" {m} " in t for m in tokens(model_name(item)))


def model_name(item):
    return re.sub(r"\s*\([^)]*\)", "", item["name"]).strip()  # drop "(Little Kid/Big Kid)" etc.


def query_for(item):
    return f"{item['brand']} {item['code']}" if item["code"] else f"{item['brand']} {model_name(item)}"


def prom_lowest(item):
    page = get(f"https://prom.ua/ua/search?search_term={urllib.parse.quote(query_for(item))}")
    i = page.find("window.ApolloCacheState")
    if i < 0:
        return None
    cache = (json.JSONDecoder().raw_decode(page[page.find("{", i):])[0]).get("_FAST_CACHE") or {}
    listing = next((v for k, v in cache.items() if k.startswith("SearchListingQuery")), None)
    prods = (((listing or {}).get("result") or {}).get("listing") or {}).get("page", {}).get("products") or []
    best = None
    for p in prods:
        pr = p.get("product") or p
        if not (pr.get("presence") or {}).get("isAvailable") or pr.get("priceCurrency") not in (None, "UAH"):
            continue
        try:
            price = float(pr.get("discountedPrice") or pr.get("price") or 0)
        except ValueError:
            continue
        if price > 0 and price >= item.get("ua_floor", 0) and title_matches(pr.get("name") or "", item) \
                and (best is None or price < best["price"]):
            best = {"price": price, "title": pr.get("name"),
                    "href": f"https://prom.ua/ua/p{pr.get('id')}-{pr.get('urlText') or ''}.html"}
    return best


def rozetka_lowest(item):
    q = urllib.parse.quote(query_for(item))
    s = get(f"https://search.rozetka.com.ua/ua/search/api/v6/?front-type=xl&country=UA&lang=ua&text={q}", True)
    ids = [g.get("id") for g in ((s.get("data") or {}).get("goods") or []) if g.get("id")][:8]
    best = None
    for gid in ids:
        try:
            g = get(f"https://product-api.rozetka.com.ua/v4/goods/get-main?front-type=xl&country=UA&lang=ua&goodsId={gid}",
                    True).get("data") or {}
        except Exception:
            continue
        if g.get("sell_status") != "available" or not g.get("price") or g["price"] < item.get("ua_floor", 0) \
                or not title_matches(g.get("title") or "", item):
            continue
        if best is None or g["price"] < best["price"]:
            best = {"price": float(g["price"]), "title": g.get("title"), "href": g.get("href")}
        time.sleep(0.3)
    return best


def season_fit(item):
    """+1 in season, -1 off season, 0 neutral (by keywords in brand/name)."""
    month = int(time.strftime("%m", time.gmtime()))
    text = f"{item['brand']} {item['name']}".lower()
    for se in CONFIG["season"].values():
        if month in se["months"]:
            if any(w in text for w in se["off"]):
                return -1
            return 1 if any(w in text for w in se["in"]) else 0
    return 0


def kasta_lowest(item):
    """Kasta.ua: retail marketplace of official brand stores; lowest in-stock current price among exact matches."""
    page = get(f"https://kasta.ua/uk/search/?q={urllib.parse.quote(query_for(item))}")
    best = None
    for chunk in page.split('href="/uk/product/')[1:]:
        pid = chunk.split('"', 1)[0]
        text = html.unescape(re.sub(r"<[^>]+>", " | ", chunk[:6000]))
        prices = [money(x) for x in re.findall(r"([\d\u202f\u00a0 ]{3,})\s*₴", text)]
        names = [t.strip() for t in text.split("|") if item["brand"].split()[0].lower() in t.lower() and len(t.strip()) > 8]
        if not prices or not names or "Оберіть розмір" not in chunk[:6000] and "size_item" not in chunk[:6000]:
            continue
        price, name = prices[0], re.sub(r'^.*?title="', "", names[0]).strip('" ')
        if re.search(r"no brand|ноу бренд|репліка|копія|аналог", name.lower()):
            continue
        if price < item.get("ua_floor", 0) or not title_matches(name, item):
            continue
        if best is None or price < best["price"]:
            best = {"price": price, "title": name, "href": f"https://kasta.ua/uk/product/{pid}",
                    "old": prices[1] if len(prices) > 1 and prices[1] > price else None}
    return best


class SourceError(Exception):
    pass


def ua_lowest(item):
    found, failed = [], False
    fns = {"Kasta": kasta_lowest, "Prom.ua": prom_lowest, "Rozetka": rozetka_lowest}
    for name, fn in ((n, fns[n]) for n in CONFIG["ua_reference"]):
        try:
            r = fn(item)
        except Exception as e:
            print(f"{name} failed for {query_for(item)}: {e}", file=sys.stderr)
            r, failed = None, True
        if r:
            r["source"] = name
            found.append(r)
    if not found and failed:
        raise SourceError("lookup failed")  # do not cache a miss caused by an error
    return min(found, key=lambda r: r["price"]) if found else None


def nbu_rate(code):
    return float(get(f"https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange?valcode={code}&json", True)[0]["rate"])


# ---------------- pricing ----------------
def price_offer(item, ua_price, usd_uah, eur_uah):
    if item["imported"]:
        goods_uah = item["price"] * (usd_uah if item["currency"] == "USD" else 1)
        if item["source"] in CONFIG["flat_shipping_uah"]:
            ship_uah = CONFIG["flat_shipping_uah"][item["source"]]
        else:
            kg = CONFIG["weight_kg"].get(item["type"], CONFIG["weight_kg"]["default"])
            ship_uah = (CONFIG["shipping_usd_fixed"] + kg * CONFIG["shipping_usd_per_kg"]) * usd_uah
        value_eur = (goods_uah + ship_uah) / eur_uah
        excess = max(0.0, value_eur - CONFIG["duty_free_eur"])
        if CONFIG["skip_over_duty_limit"] and excess > 0:
            return None
        full_vat = time.strftime("%Y-%m-%d", time.gmtime()) >= CONFIG["vat_full_value_from"]
        duty = excess * CONFIG["duty_rate"]
        vat = ((value_eur if full_vat else excess) + duty) * CONFIG["vat_rate"] if (full_vat or excess > 0) else 0.0
        tax_uah = (duty + vat) * eur_uah
    else:
        goods_uah, ship_uah, tax_uah = item["price"], CONFIG["domestic_shipping_uah"], 0.0
    cost = goods_uah + ship_uah + tax_uah
    floor = cost * (1 + CONFIG["min_margin_by_source"].get(item["source"], CONFIG["min_margin"]))
    offer = max(floor, ua_price * (1 - CONFIG["ua_discount"]))
    if offer > ua_price * CONFIG["max_ratio_to_ua"]:
        return None
    offer = int(offer // 10) * 10 + 9 if offer >= floor + 9 else int(-(-offer // 10) * 10)
    return {"cost": round(cost), "floor": round(floor), "offer": int(offer), "profit": round(offer - cost),
            "delivery_uah": round(ship_uah), "tax_uah": round(tax_uah)}


def service_price(item, usd_uah, eur_uah):
    """Full client price for the buy-for-me service (all included), with a breakdown for the owner."""
    fx = usd_uah * (1 + CONFIG["fx_buffer"])
    goods = (item["price"] + CONFIG["store_shipping_usd"].get(item["source"], 5.0)) * fx
    kg = CONFIG["weight_kg"].get(item["type"], CONFIG["weight_kg"]["default"])
    ship = ((CONFIG["shipping_usd_fixed"] + kg * CONFIG["shipping_usd_per_kg"]) * (1 + CONFIG["shipping_buffer"])
            + CONFIG["np_registration_usd"]) * fx + CONFIG["np_domestic_uah"]
    value_eur = (item["price"] * usd_uah + ship) / eur_uah
    excess = max(0.0, value_eur - CONFIG["duty_free_eur"])
    full_vat = time.strftime("%Y-%m-%d", time.gmtime()) >= CONFIG["vat_full_value_from"]
    duty = excess * CONFIG["duty_rate"]
    vat = ((value_eur if full_vat else excess) + duty) * CONFIG["vat_rate"] if (full_vat or excess > 0) else 0.0
    tax = (duty + vat) * eur_uah
    fee = max(goods * CONFIG["commission_pct"], CONFIG["commission_min_uah"])
    total = goods + ship + tax + fee
    total = int(-(-total // 10) * 10) - 1          # round up to ...9
    return {"price": total, "goods": round(goods), "delivery": round(ship), "tax": round(tax),
            "fee": round(total - goods - ship - tax), "kg": kg}


# ---------------- telegram ----------------
def bot_token():
    raw = os.environ["TELEGRAM_BOT_TOKEN"]
    m = re.search(r"\d{6,}:[A-Za-z0-9_-]{30,}", raw)  # tolerate extra text copied around the token
    if not m:
        sys.exit("TELEGRAM_BOT_TOKEN does not look like a bot token")
    return m.group(0)


def tg(method, **params):
    data = urllib.parse.urlencode(params).encode()
    for attempt in range(4):
        try:
            req = urllib.request.Request(f"https://api.telegram.org/bot{bot_token()}/{method}", data=data)
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429:  # rate limited: wait as told
                try:
                    wait = json.loads(e.read().decode()).get("parameters", {}).get("retry_after", 5)
                except Exception:
                    wait = 5
                time.sleep(min(int(wait) + 1, 60))
                continue
            if e.code < 500:
                try:
                    desc = json.loads(e.read().decode()).get("description", "")
                except Exception:
                    desc = ""
                raise RuntimeError(f"Telegram {method} {e.code}: {desc}")
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            pass
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"Telegram {method} failed after retries")


def fmt(n):
    return f"{int(n):,}".replace(",", " ")


BOT_USERNAME = None


STORE_COUNTRY = {"6pm": ("🇺🇸", "США", "американського"), "Zappos": ("🇺🇸", "США", "американського"),
                 "Shopify": ("🇺🇸", "США", "американського"),
                 "Modivo": ("🇪🇺", "ЄС", "європейського")}


def link_id(item):
    return __import__("hashlib").sha1(item["id"].encode()).hexdigest()[:12]


def register_link(item, price):
    """Store the product URL in the relay (Cloudflare KV) so the bot can resolve /start o_<id> / l_<id>.
    The URL itself never appears in the public channel or repo."""
    key = os.environ.get("LINKS_SECRET")
    if not key:
        return False
    body = json.dumps({link_id(item): {"url": item["url"], "title": f"{item['brand']} {model_name(item)}"[:60],
                                       "store": item.get("store") or item["source"], "price": price,
                                       "kind": "s" if item["source"] == "Shopify" else "z",
                                       "color": item.get("color") or "",
                                       "one_size": item.get("slot") == "one_size",
                                       "sizes": (item.get("sizes") or [])[:30]}}).encode()
    req = urllib.request.Request(CONFIG["relay_url"] + "/links", data=body,
                                 headers={"X-Links-Key": key, "content-type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode()).get("stored") == 1


def order_link(item):
    """Deep link into the bot: the relay (relay/worker.js) forwards the order to the owner; clients never see the
    owner's account. Payload: o_<id> (buy-for-me) / l_<id> (link), id resolved via the relay's KV."""
    global BOT_USERNAME
    if BOT_USERNAME is None:
        try:
            BOT_USERNAME = tg("getMe")["result"]["username"]
        except Exception:
            BOT_USERNAME = os.environ.get("BOT_USERNAME", "znyzhky_usa_eu_bot")
    return f"https://t.me/{BOT_USERNAME}?start=o_{link_id(item)}"


def domestic_price(item):
    return {"price": int(item["price"]), "goods": int(item["price"]), "delivery": 0, "tax": 0, "fee": 0, "kg": 0}


def store_link(item):
    """Direct link to a Ukrainian store. A partner link template can be enabled later via env AFF_<STORE>
    (e.g. AFF_KASTA="https://ad.admitad.com/g/XXXX/?ulp={url}"); owner 2026-12-05: not yet, plain links only."""
    tpl = os.environ.get("AFF_" + re.sub(r"[^A-Z0-9]", "", (item.get("store") or item["source"]).upper()), "")
    return tpl.replace("{url}", urllib.parse.quote(item["url"], safe="")) if "{url}" in tpl else item["url"]


def buttons(link):
    """Two ways to buy: the link only (paid in Telegram Stars) or the full buy-for-me service."""
    if not link:
        return {}
    rows = [[{"text": f"🔗 Посилання — {CONFIG['link_price_uah']} грн", "url": link.replace("start=o_", "start=l_")}],
            [{"text": "🛒 Замовити під ключ", "url": link}]]
    return {"reply_markup": json.dumps({"inline_keyboard": rows})}


GIFT_WORDS = ("bag", "tote", "crossbody", "wallet", "backpack", "scarf", "beanie", "hat", "glove", "mitten",
              "sunglass", "watch", "slipper", "candle", "set", "jewelry", "earring", "necklace", "bracelet")


def hashtags(item):
    """Telegram channels have no topics: hashtags work as clickable sections (tap #подарунки to see all)."""
    text = f"{item['name']} {item['type']}".lower()
    tags = []
    if item["slot"] == "one_size" or any(w in text for w in ("bag", "tote", "crossbody", "backpack", "wallet")):
        tags.append("#сумки_аксесуари")
    elif any(w in text for w in ("jacket", "coat", "parka", "hoodie", "sweater", "fleece", "pant", "jean", "dress",
                                 "shirt", "vest", "clothing")):
        tags.append("#одяг")
    else:
        tags.append("#взуття")
    if item["slot"] == "one_size" or any(w in text for w in GIFT_WORDS):
        tags.append("#подарунки")
    kids = re.search(r"kid|toddler|infant|youth", item["name"].lower()) or item.get("gender") == "kids"
    main = tags[0]  # #взуття / #одяг / #сумки_аксесуари
    if kids:
        tags.append("#дитяче")
    elif main in ("#взуття", "#одяг") and item.get("gender") in ("women", "men"):
        # split sections by gender: #жіноче_взуття, #чоловічий_одяг ...
        tags.append({"women": {"#взуття": "#жіноче_взуття", "#одяг": "#жіночий_одяг"},
                     "men": {"#взуття": "#чоловіче_взуття", "#одяг": "#чоловічий_одяг"}}[item["gender"]][main])
    tags.append("#" + re.sub(r"[^0-9a-zA-Zа-яА-ЯіїєґІЇЄҐ]+", "_", item["brand"]).strip("_"))
    return " ".join(tags)


def caption_domestic(item):
    size_line = "Без розміру" if item["slot"] == "one_size" else \
        "Розміри в наявності: " + (", ".join(item["sizes"][:16]) if item["sizes"] else "уточнюйте на сайті")
    disc = round(100 * (1 - item["price"] / item["original"])) if item["original"] else 0
    lines = [f"<b>{html.escape(item['name'])}</b>", html.escape(size_line), "",
             f"💰 <b>{fmt(item['price'])} грн</b> <s>{fmt(item['original'])} грн</s> (−{disc}%)", "",
             f"🇺🇦 Магазин: {html.escape(item.get('store') or item['source'])} (Україна). Купуєте напряму в магазині, "
             "доставка і повернення — за правилами магазину.", "", hashtags(item) + " #Україна"]
    return "\n".join(lines).strip()


def caption(item, sp, ua):
    if item.get("domestic"):
        return caption_domestic(item)
    if item["slot"] == "one_size":
        size_line = "Без розміру — підійде кожному"
    else:
        size_line = "Розміри: " + (", ".join(item["sizes"][:16]) if item["sizes"] else "уточнюйте")
    kids = re.search(r"\(([^)]*(kid|toddler|infant|youth)[^)]*)\)", item["name"], re.I)
    title = model_name(item) + (" (дитячі)" if kids else "")
    lines = [f"<b>{html.escape(item['brand'])} — {html.escape(title)}</b>",
             f"Колір: {html.escape(item['color'])}" if item["color"] else None,
             html.escape(size_line), "",
             f"💰 <b>{fmt(sp['price'])} грн</b> — з доставкою в Україну, все включено"]
    if ua:
        lines.append(f"В офіційних магазинах України: {fmt(ua['price'])} грн (економія {fmt(ua['price'] - sp['price'])} грн)")
    elif item["original"] > item["price"]:
        lines.append(f"У США зараз −{round(100 * (1 - item['price'] / item['original']))}% від звичайної ціни")
    flag, country, adj = STORE_COUNTRY.get(item["source"], ("🌍", "закордон", "іноземного"))
    country = f"{country} ({item['store']})" if item.get("store") else country
    lines += ["", f"{flag} Магазин: {country}",
              f"🔗 Посилання на товар — {CONFIG['link_price_uah']} грн: замовляєте самі будь-яким зручним вам сервісом доставки з США.",
              f"🛒 Під ключ — ціна вище: замовимо за вас.",
              "Оплата — лише після того, як менеджер підтвердить наявність товару і вашого розміру.",
              f"Оригінал під замовлення: товар замовляється на ваше ім'я та адресу прямо з офіційного {adj} сайту "
              "і доставляється Новою поштою до вашого відділення за 2–3 тижні.",
              f"Передоплата 100%. Повернення чи обмін у {adj.replace('ого', 'ий')} магазин ви оформлюєте самостійно, "
              "тож перевірте розмір перед оплатою.", "", hashtags(item)]
    return "\n".join(l for l in lines if l is not None).strip()


def owner_note(item, sp, ua):
    if item.get("domestic"):
        return f"Нове оголошення (Україна): {item['name']}\n{item.get('store')}: {item['url']}\n{fmt(item['price'])} грн (було {fmt(item['original'])})"
    return owner_note_import(item, sp, ua)


def owner_note_import(item, sp, ua):
    return (f"Нове оголошення [{item['slot']}]: {item['brand']} {item['name']} ({item['color']})\n"
            f"{item.get('store') or item['source']}: {item['url']}\n"
            f"Ціна ${item['price']} (звичайна ${item['original']}), вага ≈{sp['kg']} кг\n"
            f"Клієнт платить {fmt(sp['price'])} грн = товар {fmt(sp['goods'])} + доставка {fmt(sp['delivery'])} "
            f"+ мито/ПДВ {fmt(sp['tax'])} + ваша комісія {fmt(sp['fee'])}\n"
            + (f"Україна: {ua['source']} {fmt(ua['price'])} грн — {ua['href']}" if ua else "Ціни в Україні не знайдено"))


# ---------------- main ----------------
def load_state():
    try:
        return json.load(open(CONFIG["state_file"]))
    except Exception:
        return {"posted": {}, "ua_cache": {}}


def save_state(st):
    os.makedirs(os.path.dirname(CONFIG["state_file"]), exist_ok=True)
    json.dump(st, open(CONFIG["state_file"], "w"), ensure_ascii=False, indent=1)


def ping():
    """Connectivity check: bot token, channel admin rights, owner chat. Prints no secrets."""
    me = tg("getMe")["result"]["username"]
    chat = tg("getChat", chat_id=os.environ["TELEGRAM_CHANNEL"])["result"].get("title")
    adm = tg("getChatMember", chat_id=os.environ["TELEGRAM_CHANNEL"], user_id=tg("getMe")["result"]["id"])["result"]
    tg("sendMessage", chat_id=os.environ["OWNER_CHAT_ID"],
       text=f"✅ Бот @{me} підключено. Канал: {chat}. Може публікувати: {adm.get('can_post_messages')}")
    print(f"ping ok: @{me}, channel '{chat}', status {adm.get('status')}, can_post {adm.get('can_post_messages')}")


def main():
    if os.environ.get("PING") == "1":
        return ping()
    dry = os.environ.get("DRY_RUN") == "1" or not os.environ.get("TELEGRAM_BOT_TOKEN")
    state = load_state()
    # GitHub's scheduler skips/delays runs, so the workflow fires several times per hour; only the first scheduled
    # run in a ~50-minute window does the work.
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        last = state.get("last_run", 0)
        if time.time() - last < CONFIG["min_minutes_between_runs"] * 60:
            print(f"skip: last run {int((time.time() - last) / 60)} min ago")
            return
    if not dry:
        state["last_run"] = int(time.time())
        save_state(state)
    state.setdefault("posted", {})
    cache = state.setdefault("ua_cache", {})
    try:
        check_posted(state, dry)
    except Exception as e:
        print(f"re-check failed: {e}", file=sys.stderr)
    save_state(state)
    usd, eur = nbu_rate("USD"), nbu_rate("EUR")
    now, lookups = int(time.time()), 0
    for k in [k for k, v in cache.items() if now - v.get("t", 0) > 86400]:
        del cache[k]

    items = []
    for name, (fetch, _) in SOURCES.items():
        if name.lower() in CONFIG["excluded_stores"]:
            continue
        try:
            got = [i for i in fetch() if i["id"] not in state["posted"]]
        except Exception as e:
            print(f"source {name} failed: {e}", file=sys.stderr)
            got = []
        print(f"{name}: {len(got)} candidates")
        items += got
    # interleave sources so one source cannot use up the whole lookup budget
    by_src = {}
    for i in items:
        by_src.setdefault(i["source"], []).append(i)
    order = [x for pair in __import__("itertools").zip_longest(*by_src.values()) for x in pair if x]
    order.sort(key=lambda x: not x["hot"])  # hot models first for the Ukrainian price lookups (stable sort)

    recent = {v.get("key") for v in state["posted"].values() if now - v.get("t", 0) < CONFIG["repost_after_days"] * 86400}
    recent |= {re.sub(r"[^a-z0-9]+", " ", (v.get("name") or "").lower()).strip()
               for v in state["posted"].values() if now - v.get("t", 0) < CONFIG["repost_after_days"] * 86400}
    ranked = []
    for item in order:
        if re.sub(r"[^a-z0-9]+", " ", f"{item['brand']} {item['name']}".lower()).strip() in recent:
            continue
        if now - state.get("failed", {}).get(item["id"], 0) < 3 * 86400:
            continue  # failed to post recently: do not let it block the queue
        if item["source"] not in CONFIG["service_sources"]:
            continue
        if item.get("domestic"):  # Ukrainian store: honest store price, no service price, no UA lookup
            disc = 1 - item["price"] / item["original"] if item["original"] else 0
            ranked.append((0, round(disc, 1), -item["price"], item, None))
            continue
        key = f"{'+'.join(CONFIG['ua_reference'])}|{item['source']}|{query_for(item)}".lower()
        if key in cache:
            ua = cache[key].get("ua")
        elif lookups < CONFIG["max_lookups"]:
            lookups += 1
            if item["currency"] == "USD" and item["original"]:
                # official Ukrainian retail is rarely below the US list price: cheaper = reseller/fake/other item
                item["ua_floor"] = 0.85 * item["original"] * usd
            try:
                ua = ua_lowest(item)
                cache[key] = {"t": now, "ua": ua}
            except SourceError:
                ua = None
            time.sleep(CONFIG["lookup_delay_s"])
        else:
            ua = None
        sp = service_price(item, usd, eur)
        disc = 1 - item["price"] / item["original"] if item["original"] else 0
        # owner 2026-12-05: no seasonality; the deepest discounts and the cheapest prices first
        if ua and sp["price"] <= ua["price"] * (1 - CONFIG["min_saving_vs_ua"]) \
                and ua["price"] - sp["price"] >= CONFIG["min_saving_uah"]:
            ranked.append((1, round(disc, 1), -sp["price"], item, ua))      # proven big saving vs official store
        elif disc >= CONFIG["min_discount_any"] and not (ua and sp["price"] > ua["price"]):
            ranked.append((0, round(disc, 1), -sp["price"], item, None))    # deep US discount
    ranked.sort(key=lambda r: (r[0], r[1], r[2]), reverse=True)
    print(f"ranked {len(ranked)} (with UA saving: {sum(1 for r in ranked if r[0] == 2)}), lookups {lookups}")

    picks, enriched = [], 0
    model_key = lambda it: re.sub(r"[^a-z0-9]+", " ", f"{it['brand']} {model_name(it)}".lower()).strip()
    for tier, disc_band, neg_price, item, ua in ranked:
        if len(picks) >= CONFIG["posts_per_run"] or enriched >= CONFIG["max_enrich"]:
            break
        if any(model_key(p[0]) == model_key(item) for p in picks):
            continue  # one colour of a model per run
        shop = item.get("store") or item["source"]
        if sum(1 for p in picks if (p[0].get("store") or p[0]["source"]) == shop) >= CONFIG["max_per_store"]:
            continue  # variety: several stores per run
        enriched += 1
        try:
            if not SOURCES[item["source"]][1](item):
                continue  # sold out
        except Exception as e:
            print(f"enrich failed {item['url']}: {e}", file=sys.stderr)
            continue
        sp = domestic_price(item) if item.get("domestic") else service_price(item, usd, eur)  # real product type
        if ua and (sp["price"] > ua["price"] * (1 - CONFIG["min_saving_vs_ua"])
                   or ua["price"] - sp["price"] < CONFIG["min_saving_uah"]):
            continue
        if dedupe_key(item) in recent:
            continue
        slot = item["slot"]
        print(f"  [{slot}] tier {tier} {item['source']} {item['brand']} {item['name']}: client {sp['price']} "
              f"UA {ua and ua['price']} fee {sp['fee']}")
        if slot in CONFIG["slots"] and sum(1 for p in picks if p[0]["slot"] == slot) < CONFIG["max_per_slot"][slot]:
            picks.append((item, ua, sp))

    save_state(state)
    if not picks:
        print(f"No qualifying offer this run (lookups {lookups}).")
        return
    for n, (item, ua, pr) in enumerate(picks):
        slot = item["slot"]
        if n:
            time.sleep(4)  # be gentle with Telegram limits
        cap, note = caption(item, pr, ua), owner_note(item, pr, ua)
        link = None if item.get("domestic") else order_link(item)
        if dry:
            print(f"DRY RUN [{slot}]\nphotos: {len(item.get('images') or [])}\n{cap}\n[button] {link}\n---\n{note}\n")
            continue
        try:
            if not item.get("domestic") and not register_link(item, pr["price"]):
                print(f"link registration failed for {item['url']}", file=sys.stderr)
                continue
            today = time.strftime("%Y-%m-%d", time.gmtime())
            loud = state.get("last_loud") != today and int(time.strftime("%H", time.gmtime())) >= CONFIG["loud_hour_utc"]
            msgs = post_item(item, pr, cap, note, link, silent=not loud)
            if loud:
                state["last_loud"] = today
        except Exception as e:
            print(f"post failed for {item['brand']} {item['name']}: {e}", file=sys.stderr)
            state.setdefault("failed", {})[item["id"]] = now
            save_state(state)
            continue
        state["posted"][item["id"]] = {"t": now, "slot": slot, "offer": pr["price"], "key": dedupe_key(item),
                                       "name": f"{item['brand']} {item['name']}", "url": item["url"],
                                       "source": item["source"], "color": item.get("color") or "", "cap": cap,
                                       "msgs": msgs, "link_id": link_id(item)}
        print(f"Posted [{slot}]: {item['brand']} {item['name']}")
        save_state(state)


def post_item(item, pr, cap, note, link, silent=True):
    """Post to the channel; returns where the caption and the order buttons live (for later sold-out edits).
    Owner 2026-12-05: posts are silent; only one post a day rings (CONFIG loud_hour_utc)."""
    ch = os.environ["TELEGRAM_CHANNEL"]
    quiet = {"disable_notification": "true"} if silent else {}
    extra = buttons(link) if link else {"reply_markup": json.dumps({"inline_keyboard": [[
        {"text": f"🛍 Купити на {item.get('store') or item['source']}", "url": store_link(item)}]]})}
    photos = (item.get("images") or [])[:CONFIG["photos_per_post"]]
    msgs = {"cap": None, "btn": None, "kind": None, "btn_text": None}
    if len(cap) > 1000:  # Telegram media captions are limited to 1024 characters
        cap = cap[:990].rsplit("\n", 1)[0] + "\n…"
    res = None
    if len(photos) >= 2:
        media = [{"type": "photo", "media": u} for u in photos]
        media[0].update(caption=cap, parse_mode="HTML")
        for attempt in range(3):  # a photo Telegram cannot fetch (WEBPAGE_CURL_FAILED) -> drop just that photo
            try:
                res = tg("sendMediaGroup", chat_id=ch, media=json.dumps(media), **quiet).get("result") or []
                break
            except RuntimeError as e:
                bad = re.search(r"message #(\d+)", str(e))
                if not bad or len(media) <= 2:
                    print(f"album failed ({e}); falling back to one photo", file=sys.stderr)
                    photos = [m["media"] for m in media if m["media"]][:1]
                    break
                del media[int(bad.group(1)) - 1]
                if "caption" not in media[0]:
                    media[0].update(caption=cap, parse_mode="HTML")
    if res:
        msgs.update(cap=res[0]["message_id"] if res else None, kind="album")
        if True:  # albums cannot carry buttons: a short message with the buttons follows
            bt = f"🛒 <b>{html.escape(item['brand'])} {html.escape(model_name(item))}</b> — {fmt(pr['price'])} грн"
            r = tg("sendMessage", chat_id=ch, text=bt, parse_mode="HTML", disable_notification="true",
                   **extra).get("result") or {}
            msgs.update(btn=r.get("message_id"), btn_text=bt)
    elif (photos or [item["image"]])[0]:
        try:
            r = tg("sendPhoto", chat_id=ch, photo=(photos or [item["image"]])[0], caption=cap, parse_mode="HTML",
                   **quiet, **extra).get("result") or {}
            msgs.update(cap=r.get("message_id"), btn=r.get("message_id"), kind="photo")
        except RuntimeError as e:
            print(f"photo failed ({e}); posting text only", file=sys.stderr)
            r = tg("sendMessage", chat_id=ch, text=cap, parse_mode="HTML", **quiet, **extra).get("result") or {}
            msgs.update(cap=r.get("message_id"), btn=r.get("message_id"), kind="text")
    else:
        r = tg("sendMessage", chat_id=ch, text=cap, parse_mode="HTML", **quiet, **extra).get("result") or {}
        msgs.update(cap=r.get("message_id"), btn=r.get("message_id"), kind="text")
    if os.environ.get("OWNER_CHAT_ID"):
        try:
            tg("sendMessage", chat_id=os.environ["OWNER_CHAT_ID"], text=note, disable_web_page_preview="true")
        except Exception as e:  # the channel post already went out: do not repost it
            print(f"owner note failed: {e}", file=sys.stderr)
    return msgs


# ---------------- sold-out handling (owner decision 2026-12-05) ----------------
SOLD_BANNER = "❌ <b>ПРОДАНО — немає в наявності</b>\n\n"


def still_available(entry):
    """True / False from the live store page; None when the check itself failed (then we do nothing)."""
    url, color = entry.get("url", ""), entry.get("color") or ""
    try:
        if entry.get("source") == "Shopify":
            j = get(url.split("?")[0] + ".js", True)
            names = [str(o.get("name", o) if isinstance(o, dict) else o).lower() for o in j.get("options") or []]
            ci = names.index("color") if "color" in names else -1
            return any(v.get("available") and (ci < 0 or not color or v["options"][ci] == color)
                       for v in j.get("variants") or [])
        if entry.get("source") == "Kasta":
            page = get(url)
            return "Оберіть розмір" in page or "Додати в кошик" in page
        m = re.search(r"/color/(\d+)", url)
        if not m:
            return None
        page = get(url)
        return any(int(x) > 0 for x in re.findall(r'"colorId":"%s","countryOrUnit":"\w+"[^{}]*?"onHand":(\d+)' % m.group(1), page))
    except urllib.error.HTTPError as e:
        return False if e.code == 404 else None
    except Exception:
        return None


def mark_sold(entry):
    """Strike the post: banner on the caption, order buttons removed (the button message says 'sold')."""
    ch, msgs = os.environ["TELEGRAM_CHANNEL"], entry.get("msgs") or {}
    if not msgs.get("cap"):
        return False
    empty = json.dumps({"inline_keyboard": []})
    tg("editMessageCaption" if msgs.get("kind") in ("album", "photo") else "editMessageText", chat_id=ch,
       message_id=msgs["cap"], parse_mode="HTML",
       **({"caption": SOLD_BANNER + entry.get("cap", "")[:900]} if msgs.get("kind") in ("album", "photo")
          else {"text": SOLD_BANNER + entry.get("cap", "")}),
       **({"reply_markup": empty} if msgs.get("btn") == msgs.get("cap") else {}))
    if msgs.get("btn") and msgs.get("btn") != msgs.get("cap"):
        tg("editMessageText", chat_id=ch, message_id=msgs["btn"], parse_mode="HTML",
           text="❌ <s>" + re.sub(r"</?b>", "", msgs.get("btn_text") or "") + "</s> — немає в наявності",
           reply_markup=empty)
    return True


def check_posted(state, dry):
    """Re-check older posts each run; sold out -> mark the post and stop taking orders for it."""
    now = int(time.time())
    todo = sorted((v for v in state["posted"].values()
                   if v.get("msgs") and not v.get("sold") and now - v.get("t", 0) < CONFIG["recheck_days"] * 86400
                   and now - v.get("checked", v.get("t", 0)) > CONFIG["recheck_every_h"] * 3600),
                  key=lambda v: v.get("checked", v.get("t", 0)))[:CONFIG["recheck_per_run"]]
    sold = 0
    for v in todo:
        ok = still_available(v)
        v["checked"] = now
        if ok is False:
            if dry:
                print(f"DRY sold out: {v.get('name')}")
            else:
                try:
                    if mark_sold(v):
                        v["sold"] = now
                        sold += 1
                        mark_link_sold(v)
                except Exception as e:
                    print(f"mark sold failed for {v.get('name')}: {e}", file=sys.stderr)
        time.sleep(1)
    print(f"re-checked {len(todo)} posts, sold out {sold}")


def mark_link_sold(v):
    """Tell the relay the product is gone, so the bot answers 'sold out' even before its own live check."""
    key = os.environ.get("LINKS_SECRET")
    if not key or not v.get("link_id"):
        return
    body = json.dumps({v["link_id"]: {"url": v["url"], "title": v.get("name", "")[:60], "sold": True}}).encode()
    req = urllib.request.Request(CONFIG["relay_url"] + "/links", data=body,
                                 headers={"X-Links-Key": key, "content-type": "application/json", "User-Agent": UA})
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except Exception:
        pass


if __name__ == "__main__":
    main()
