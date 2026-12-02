#!/usr/bin/env python3
"""Probe: LEGO.com US sale sets vs Ukrainian retail (Rozetka + Kasta) by set number. Prints a savings table."""
import json, os, re, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bot  # noqa: E402

def lego_sale(pages=6):
    out, seen = [], set()
    for p in range(1, pages + 1):
        h = bot.get(f"https://www.lego.com/en-us/categories/sales-and-deals?page={p}")
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', h, re.S)
        if not m:
            break
        d = json.loads(m.group(1))
        ap = d["props"].get("pageProps", {}).get("__APOLLO_STATE__") or {}
        new = 0
        for k, v in ap.items():
            if not k.startswith("SingleVariantProduct:") or v.get("productCode") in seen:
                continue
            var = ap.get((v.get("variant") or {}).get("__ref", ""), {})
            a = var.get("attributes") or {}
            if not a.get("canAddToBag"):
                continue
            price = (var.get("price") or {}).get("centAmount", 0) / 100
            lst = (var.get("listPrice") or {}).get("centAmount", 0) / 100
            seen.add(v["productCode"]); new += 1
            out.append({"code": v["productCode"], "name": v.get("name"), "price": price, "list": lst,
                        "pieces": a.get("pieceCount") or 0, "url": "https://www.lego.com" + v.get("pdpPath", "")})
        if not new:
            break
        time.sleep(1)
    return out

def ua_price(code):
    it = bot.make_item(brand="LEGO", name=code, code=code)
    best = None
    for fn in (bot.kasta_lowest, bot.rozetka_lowest):
        try:
            r = fn(it)
        except Exception as e:
            r = None
        if r and (best is None or r["price"] < best["price"]):
            best = r
        time.sleep(1.5)
    return best

if __name__ == "__main__":
    usd, eur = bot.nbu_rate("USD"), bot.nbu_rate("EUR")
    sets = [s for s in lego_sale() if s["price"] >= 20]
    print(f"{len(sets)} sale sets >= $20", file=sys.stderr)
    rows = []
    for s in sets[:40]:
        ua = ua_price(s["code"])
        kg = round(0.3 + s["pieces"] * 0.0017, 2)
        it = bot.make_item(source="LEGO", price=s["price"], currency="USD", imported=True, type="LEGO")
        bot.CONFIG["weight_kg"]["LEGO"] = kg
        sp = bot.service_price(it, usd, eur)
        rows.append((s, ua, sp))
        print(f"{s['code']:>6} {s['name'][:34]:34} ${s['price']:>6} (was {s['list']:>6}) {kg}kg -> client {sp['price']:>6} "
              f"| UA {ua['price'] if ua else '-':>8} | save {int(ua['price'] - sp['price']) if ua else '-'}")
