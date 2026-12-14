"""Live prices for UFC fights on Kalshi, the exchange behind Robinhood's prediction markets, from its free
public market-data API (no account needed). Each fighter has a Yes contract that pays $1 if they win:
the ask is what buying one costs now, the bid what selling one gets.

Writes docs/data/kalshi.json (fighter -> prices, for the bet slip) and appends each snapshot to
data/kalshi_history.csv, so we can later test whether these prices are a better guide than the sportsbooks'.

Run:  python src/kalshi.py
"""
import datetime as dt, json, os
import pandas as pd
import requests
from common import path, SITE
from config import OFFLINE
from names import same_fighter, surname_match

API = "https://api.elections.kalshi.com/trade-api/v2/markets"
SERIES = "KXUFCFIGHT"


def markets():
    out, cursor = [], None
    for _ in range(20):
        params = {"series_ticker": SERIES, "status": "open", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        r = requests.get(API, params=params, timeout=30, headers={"User-Agent": "octagon-edge (personal research)"})
        r.raise_for_status()
        js = r.json()
        out += js.get("markets", [])
        cursor = js.get("cursor")
        if not cursor:
            break
    return out


def price(v):
    try:
        v = float(v)
        return round(100 * v, 1) if v > 0 else None     # dollars -> cents; 0 means no order on that side
    except (TypeError, ValueError):
        return None


def main():
    if OFFLINE:
        return
    ms = markets()
    card = pd.read_csv(path("espn_card.csv")) if os.path.exists(path("espn_card.csv")) else pd.DataFrame()
    if card.empty:
        print(f"Kalshi: {len(ms)} open UFC markets; no card to match")
        return
    by_event = {}
    for m in ms:
        by_event.setdefault(m.get("event_ticker"), []).append(m)
    names = [n for ab in zip(card["a"], card["b"]) for n in ab]
    opp = {**dict(zip(card["a"], card["b"])), **dict(zip(card["b"], card["a"]))}
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    out, hist = {}, []
    for ev, mk in by_event.items():
        sides = [m.get("yes_sub_title") or "" for m in mk]
        for m in mk:
            who = m.get("yes_sub_title") or ""
            hit = [n for n in names if same_fighter(who, n)]
            if len(hit) != 1:
                hit = [n for n in names if surname_match(who, n)]
            if len(hit) != 1:
                continue
            n = hit[0]
            other = [s for s in sides if s != who]
            if other and not (same_fighter(other[0], opp[n]) or surname_match(other[0], opp[n])):
                continue   # same name, different fight
            row = {"ask": price(m.get("yes_ask_dollars")), "bid": price(m.get("yes_bid_dollars")),
                   "last": price(m.get("last_price_dollars")), "ticker": m.get("ticker"), "event": ev}
            out[n] = row
            hist.append({"run": now, "fighter": n, "opponent": opp[n], **row,
                         "volume": m.get("volume_fp"), "open_interest": m.get("open_interest_fp")})
    os.makedirs(os.path.join(SITE, "data"), exist_ok=True)
    json.dump({"updated": now, "source": "Kalshi", "fighters": out}, open(os.path.join(SITE, "data", "kalshi.json"), "w"), indent=1)
    if hist:
        f = path("kalshi_history.csv")
        pd.DataFrame(hist).to_csv(f, mode="a", header=not os.path.exists(f), index=False)
    print(f"Kalshi: {len(ms)} open markets, {len(out)} of {len(names)} card fighters matched")


if __name__ == "__main__":
    main()
