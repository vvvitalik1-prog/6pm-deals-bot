# Supplier sources

| Source | Status | Notes |
| --- | --- | --- |
| 6pm (USA) | ✅ live | listing/product JSON, UPC per size |
| Zappos (USA) | ✅ live | same platform as 6pm |
| Modivo.ua (ships from Poland) | ✅ live | HTML tiles, manufacturer code in URL → exact matching; import taxes apply |
| Intertop (UA) | ⏳ needs headless browser | Cloudflare challenge on plain HTTP |
| Michael Kors, Macy's, UGG, Zalando, Timberland, New Balance, Levi's | ⏳ needs headless browser | 403 bot protection on plain HTTP (2026-12-01) |
| Amazon, eBay | 🚫 excluded (owner decision) | ordering there is unreliable for the owner; never add them |

Candidate stores come from the NP Shopping catalog (468 stores, API `https://npshopping.com/api/catalog/shops?page=N`),
ranked by how many NP Shopping orders they get (Amazon/eBay excluded): 6pm, Victoria's Secret, Gap, Walmart, Michael Kors,
Old Navy, Sephora, Zappos, Sportsdirect, Forever 21, UGG, Backcountry, Macy's, Under Armour, Levi's, Timberland,
New Balance, Zalando, J.Crew, Reebok, Mango, Foot Locker, Vans, Guess, Nike, Adidas.
