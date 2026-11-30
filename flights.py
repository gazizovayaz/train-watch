"""
Hot flight deals from Bangkok to Asia (round trip), sent to Telegram.

Data: Travelpayouts / Aviasales Data API (free). These are prices that real
users found in Aviasales searches recently (cached), not a live airline search.
Every alert has a link to check the live price.

Rule: departure in the next DAYS_AHEAD days, round trip, price at least
DISCOUNT% below the usual price for that destination (median of the month).

Settings come from environment variables (set in the workflow file).
"""

import json
import os
import statistics
from datetime import datetime, timedelta, timezone

import requests

API = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
ORIGIN = os.environ.get("ORIGIN", "BKK")
DAYS_AHEAD = int(os.environ.get("DAYS_AHEAD", "3"))           # today + next N days
DISCOUNT = float(os.environ.get("DISCOUNT", "40"))            # % below usual
MAX_TRIP_DAYS = int(os.environ.get("MAX_TRIP_DAYS", "14"))    # return within N days
MIN_SAMPLES = 5                                               # need enough prices to know "usual"
TP_TOKEN = os.environ["TRAVELPAYOUTS_TOKEN"]
TG_TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
STATE_FILE = "flights_state.json"
BKK = timezone(timedelta(hours=7))

# Asian countries (ISO codes). Thailand itself is excluded: only trips abroad.
ASIA = set("""
AF AM AZ BD BH BN BT CN CY GE HK ID IL IN IQ IR JO JP KG KH KP KR KW KZ LA LB LK
MM MN MO MV MY NP OM PH PK PS QA SA SG SY TJ TL TM TR TW AE UZ VN YE
""".split())


def api(params):
    params = {**params, "origin": ORIGIN, "currency": "thb", "one_way": "false",
              "sorting": "price", "limit": 1000, "token": TP_TOKEN}
    r = requests.get(API, params=params, timeout=30)
    r.raise_for_status()
    j = r.json()
    if not j.get("success"):
        raise RuntimeError(j)
    return j.get("data") or []


def load_cities():
    """City/airport code -> (country code, English name)."""
    out = {}
    for kind in ("cities", "airports"):
        r = requests.get(f"https://api.travelpayouts.com/data/en/{kind}.json", timeout=60)
        r.raise_for_status()
        for c in r.json():
            code = c.get("code")
            if code and code not in out:
                out[code] = (c.get("country_code"), c.get("name") or code)
    return out


def telegram(text):
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      data={"chat_id": CHAT_ID, "text": text,
                            "disable_web_page_preview": "true"}, timeout=20)
    print("telegram:", r.status_code)


def trip_days(t):
    d = datetime.fromisoformat(t["departure_at"]).date()
    r = datetime.fromisoformat(t["return_at"]).date()
    return d, r, (r - d).days


def main():
    today = datetime.now(BKK).date()
    cities = load_cities()

    # 1) Cheapest round trips found for each departure day: today .. today+N
    candidates = []
    for i in range(DAYS_AHEAD + 1):
        day = today + timedelta(days=i)
        for t in api({"departure_at": day.isoformat()}):
            if not t.get("return_at"):
                continue
            country, _ = cities.get(t["destination"], (None, None))
            if country not in ASIA:
                continue
            dep, ret, length = trip_days(t)
            if 1 <= length <= MAX_TRIP_DAYS:
                candidates.append(t)

    # keep the cheapest offer per destination
    best = {}
    for t in candidates:
        d = t["destination"]
        if d not in best or t["price"] < best[d]["price"]:
            best[d] = t
    print(f"{len(best)} Asian destinations with flights in the next {DAYS_AHEAD} days")

    # 2) Usual price per destination: median round-trip price this month and next
    months = sorted({today.strftime("%Y-%m"), (today + timedelta(days=31)).strftime("%Y-%m")})
    deals = []
    for dest, t in best.items():
        prices = []
        for m in months:
            try:
                prices += [x["price"] for x in api({"destination": dest, "departure_at": m})]
            except Exception as e:  # noqa: BLE001
                print("baseline error", dest, e)
        if len(prices) < MIN_SAMPLES:
            continue
        usual = statistics.median(prices)
        off = round((1 - t["price"] / usual) * 100)
        if off >= DISCOUNT:
            deals.append((off, t, usual))

    # 3) Tell only about new deals (or the same deal got cheaper)
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}
    new_state = {}
    fresh = []
    for off, t, usual in sorted(deals, key=lambda x: -x[0]):
        dep, ret, length = trip_days(t)
        key = f"{t['destination']}#{dep}#{ret}"
        new_state[key] = t["price"]
        if key not in state or t["price"] < state[key]:
            fresh.append((off, t, usual, dep, ret, length))

    if fresh:
        lines = ["🔥 Горячие билеты из Бангкока (туда-обратно)", ""]
        for off, t, usual, dep, ret, length in fresh[:10]:
            name = cities.get(t["destination"], (None, t["destination"]))[1]
            stops = "прямой" if t.get("transfers", 0) == 0 else f"пересадок: {t['transfers']}"
            lines.append(
                f"✈️ {name} ({t['destination']}) — {t['price']:,} ฿, обычно ~{int(usual):,} ฿ (−{off}%)\n"
                f"   {dep:%d.%m} → {ret:%d.%m} ({length} дн.), {t.get('airline', '')}, {stops}\n"
                f"   https://www.aviasales.com{t.get('link', '')}"
            )
        lines += ["", "Цены из недавних поисков Aviasales — проверьте по ссылке перед покупкой."]
        telegram("\n".join(lines).replace(",", " "))

    with open(STATE_FILE, "w") as f:
        json.dump(new_state, f, indent=1, sort_keys=True)
    print(f"deals: {len(deals)}, new: {len(fresh)}")

    if os.environ.get("RUN_KIND") == "workflow_dispatch":
        telegram(f"🤖 Тест бота авиабилетов. Направлений в Азии на ближайшие дни: {len(best)}. "
                 f"Горячих (−{int(DISCOUNT)}% и больше): {len(deals)}.")


if __name__ == "__main__":
    main()
