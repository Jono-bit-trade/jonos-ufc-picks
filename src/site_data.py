"""Fighter profiles and past cards for the website.

Writes (deterministic, so unchanged fighters don't create new commits):
  docs/data/fighters/index.json        every fighter: name, record, rating, division, photo id
  docs/data/fighters/<slug>.json       one fighter: bio, record, how they win and lose, style
                                       stats, rating history and every UFC fight
  docs/data/events/index.json          every past card, newest first
  docs/data/events/<slug>.json         one card: every bout with result, odds, the model's
                                       pre-fight chance and the expert consensus where known

Photos are ESPN headshots, linked by ESPN athlete id (from the ESPN feeds), not copied.
Run:  python src/site_data.py
"""
import json, os, re, unicodedata, warnings, datetime as dt
warnings.filterwarnings("ignore")
import numpy as np
import pandas as pd
from common import path, SITE, no_vig, payout
from config import GLICKO, WIN_SCORE, EDGE, ANALYST_STAKE
from picks import our_side, expert_lean, stake, winner_side, tier
from config import EXPERT_LEAN_AS_PICK as LEAN_AS_PICK, LINE_MOVE_AGAINST
from get_odds import norm as wnorm
from ratings import Glicko2, SCALE

OUT = os.path.join(SITE, "data")



def line_moves():
    """Line movement per fight from ESPN's per-book opening and closing lines (same books at both ends,
    averaged): fair chance for A at close minus at open, keyed date|a|b. Mostly 2023 on."""
    from get_odds import norm as wnorm
    try:
        from common import pregame_books
        h = pregame_books(read("espn_odds_history.csv")).dropna(subset=["open_a", "open_b", "close_a", "close_b"])
    except Exception:
        return {}
    h = h.assign(mv=no_vig(h["close_a"], h["close_b"]) - no_vig(h["open_a"], h["open_b"]))
    h["k"] = [f"{d}|{wnorm(a)}|{wnorm(b)}" for d, a, b in zip(h["date"], h["a"], h["b"])]
    return h.groupby("k")["mv"].mean().dropna().to_dict()

def slug(s):
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "unknown"


def num(x, nd=None):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    if x != x:
        return None
    return round(x, nd) if nd is not None else int(round(x))


def read(name, **kw):
    f = path(name)
    return pd.read_csv(f, **kw) if os.path.exists(f) else pd.DataFrame()


def norm(n):
    from get_odds import norm as _n
    return _n(n)


def write(rel, obj):
    f = os.path.join(OUT, rel)
    os.makedirs(os.path.dirname(f), exist_ok=True)
    txt = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    if os.path.exists(f) and open(f, encoding="utf-8").read() == txt:
        return
    open(f, "w", encoding="utf-8").write(txt)


def espn_lookup():
    """ESPN athlete id and latest pro record per fighter, and event names by date."""
    ids, recs, events = {}, {}, {}
    for f in ["espn_history.csv", "espn_results.csv", "espn_card.csv"]:
        d = read(f, dtype={"espn_id_a": str, "espn_id_b": str})
        if d.empty or "espn_id_a" not in d:
            continue
        d = d.sort_values("date")
        for r in d.itertuples():
            for s in "ab":
                n, i, rec = getattr(r, s), getattr(r, f"espn_id_{s}"), getattr(r, f"record_{s}", None)
                if isinstance(i, str) and i:
                    ids[norm(n)] = i
                if isinstance(rec, str):
                    recs[norm(n)] = rec
            if isinstance(r.event, str) and r.event:
                events.setdefault(r.date, r.event)
    return ids, recs, events


def ratings_through(fights):
    """Each fight's ratings before and after, for both fighters."""
    G = Glicko2(**GLICKO)
    rows = []
    for f in fights.itertuples():
        d = pd.Timestamp(f.date)
        pre = [G.state(n, d) for n in (f.a, f.b)]
        w = WIN_SCORE.get(f.finish, 1.0) if isinstance(f.finish, str) else 1.0
        score = {"a": w, "b": 1 - w, "draw": 0.5}.get(f.winner)
        if score is not None:
            G.play(f.a, f.b, score, d)
        post = [G.state(n, d) for n in (f.a, f.b)]
        rows.append((1500 + SCALE * pre[0][0], 1500 + SCALE * pre[1][0], SCALE * pre[0][1], SCALE * pre[1][1],
                     1500 + SCALE * post[0][0], 1500 + SCALE * post[1][0], SCALE * post[0][1], SCALE * post[1][1]))
    r = pd.DataFrame(rows, columns=["pre_a", "pre_b", "rd_pre_a", "rd_pre_b", "post_a", "post_b", "rd_a", "rd_b"],
                     index=fights.index)
    return fights.join(r)


def style_stats(stats):
    """Career per-minute stats per fighter from the fight stats table."""
    if stats.empty:
        return {}
    s = stats.copy()
    s["mins"] = pd.to_numeric(s["fight_secs"], errors="coerce").fillna(0) / 60
    g = s.groupby("fighter").agg(mins=("mins", "sum"), fights=("mins", "size"), sig_l=("sig_landed", "sum"),
                                 sig_att=("sig_att", "sum"), sig_abs=("sig_absorbed", "sum"),
                                 td_l=("td_landed", "sum"), td_att=("td_att", "sum"),
                                 td_allowed=("td_allowed", "sum"), td_faced=("td_faced", "sum"),
                                 sub=("sub_att", "sum"), ctrl=("ctrl_secs", "sum"), kd=("kd", "sum"))
    out = {}
    for name, r in g.iterrows():
        if r["mins"] < 1:
            continue
        m = r["mins"]
        out[norm(name)] = {
            "fights_with_stats": int(r["fights"]), "minutes": round(m, 1),
            "sig_strikes_landed_per_min": round(r["sig_l"] / m, 2),
            "sig_strikes_absorbed_per_min": round(r["sig_abs"] / m, 2),
            "sig_strike_accuracy": round(r["sig_l"] / r["sig_att"], 3) if r["sig_att"] else None,
            "takedowns_per_15": round(15 * r["td_l"] / m, 2),
            "takedown_accuracy": round(r["td_l"] / r["td_att"], 3) if r["td_att"] else None,
            "takedown_defense": round(1 - r["td_allowed"] / r["td_faced"], 3) if r["td_faced"] else None,
            "submission_attempts_per_15": round(15 * r["sub"] / m, 2),
            "control_time_share": round(r["ctrl"] / 60 / m, 3),
            "knockdowns_per_15": round(15 * r["kd"] / m, 2),
        }
    return out


# ---- grappling flags ----
BIG_TD, BIG_SUB = 2.5, 1.0        # per 15 min: about the top 15% of UFC fighters (3+ fights)
GOOD_TD_DEF, MAX_SUB_LOSS_RATE = 0.80, 0.10


def grappling_sources():
    """Career grappling numbers per fighter: UFC.com (takedown defense included) first,
    the Ultimate UFC Dataset's career averages as a fallback for takedowns and submissions."""
    out = {}
    raw = path("raw", "ufc-master.csv")
    if os.path.exists(raw):
        u = pd.read_csv(raw, usecols=lambda c: c in ("date", "R_fighter", "B_fighter", "R_avg_TD_landed", "B_avg_TD_landed",
                                                     "R_avg_SUB_ATT", "B_avg_SUB_ATT"))
        for c in ("R", "B"):
            d = u[["date", f"{c}_fighter", f"{c}_avg_TD_landed", f"{c}_avg_SUB_ATT"]].sort_values("date")
            for r in d.itertuples(index=False):
                out[norm(r[1])] = {"td_per15": num(r[2], 2), "sub_per15": num(r[3], 2), "source": "dataset"}
    a = read("ufc_athletes.csv")
    if not a.empty and "status" in a:
        for r in a[a["status"] == "ok"].itertuples():
            cur = out.get(norm(r.name), {})
            for col in ("birthplace", "trains_at", "fighting_style"):
                v = getattr(r, col, None)
                if isinstance(v, str) and v.strip():
                    cur[col] = v.strip()
            for col in ("td_per15", "sub_per15", "td_def", "str_def", "slpm", "sapm", "str_acc", "kd_per15", "avg_time",
                        "head", "body", "leg", "standing", "clinch", "ground"):
                v = getattr(r, col, None)
                if v == v and v is not None:
                    cur[col] = round(float(v), 3)
            cur["source"] = "UFC.com"
            out[norm(r.name)] = cur
    return out


def grappling(g, losses, src):
    """Grappling numbers and flags for one fighter. Flags need 3+ UFC fights (4+ for defense)."""
    n = int(g["result"].isin(["W", "L", "D"]).sum())
    sub_losses = int((losses["method"] == "SUB").sum())
    td, sub, tdd = src.get("td_per15"), src.get("sub_per15"), src.get("td_def")
    flags = []
    if n >= 3 and ((td or 0) >= BIG_TD or (sub or 0) >= BIG_SUB):
        why = [f"{td:.1f} takedowns" if (td or 0) >= BIG_TD else None, f"{sub:.1f} sub attempts" if (sub or 0) >= BIG_SUB else None]
        flags.append({"flag": "Big grappler", "why": " and ".join(x for x in why if x) + " per 15 min"})
    if n >= 4 and tdd is not None and tdd >= GOOD_TD_DEF and sub_losses / n <= MAX_SUB_LOSS_RATE:
        flags.append({"flag": "Grappling defense",
                      "why": f"stops {round(100 * tdd)}% of takedowns, submitted {sub_losses} time{'s' if sub_losses != 1 else ''} in {n} UFC fights"})
    return {**{k: v for k, v in src.items() if k != "source"},
            "td_per15": td, "sub_per15": sub, "td_def": tdd, "str_def": src.get("str_def"), "sub_losses": sub_losses,
            "ufc_fights": n, "source": src.get("source"), "flags": flags}


RECORD_FROM = "2020"   # 2016-2019 predictions had too little history behind them (the line blend
                       # learned from only 1-2 years), so the record starts in 2020. Those years
                       # are still used for training, ratings and fighter histories.



def line_call(fair_a, winner, odds_a, odds_b, model_side=None):
    """The betting favorite as a pick: did it win, units betting it, and whether our model agreed."""
    if fair_a is None or fair_a != fair_a or abs(fair_a - 0.5) < 1e-9 or winner not in ("a", "b"):
        return None
    side = "a" if fair_a > 0.5 else "b"
    o = odds_a if side == "a" else odds_b
    right = side == winner
    u = (float(payout(o)) if right else -1.0) if o is not None and o == o else None
    return {"right": right, "units": round(u, 3) if u is not None else None, "p_fav": round(max(fair_a, 1 - fair_a), 3),
            "agree": None if model_side is None else model_side == side}

def track_record(rows):
    """The model's record by year and in total: winners picked, and units from betting
    (1) the model's winner at the moneyline, (2) only value picks, where the model beat the line."""
    def summary(rs):
        picks = [r["pick"] for r in rs if r["pick"]]
        bets = [x for x in picks if x["units"] is not None]
        vals = [r["value"] for r in rs if r["value"]]
        ours = [r["our"] for r in rs if r.get("our")]
        leans = [r["our"] for r in rs if r.get("our") and r["our"].get("from_experts")]
        return {"picks": len(picks), "right": sum(x["right"] for x in picks),
                "pct": round(100 * sum(x["right"] for x in picks) / len(picks), 1) if picks else None,
                "bets": len(bets), "units": round(sum(x["units"] for x in bets), 1),
                "roi_pct": round(100 * sum(x["units"] for x in bets) / len(bets), 1) if bets else None,
                "value_bets": len(vals), "value_won": sum(x["right"] for x in vals),
                "value_pct": round(100 * sum(x["right"] for x in vals) / len(vals), 1) if vals else None,
                "value_units": round(sum(x["units"] for x in vals), 1),
                "value_roi_pct": round(100 * sum(x["units"] for x in vals) / len(vals), 1) if vals else None,
                "our_bets": len(ours), "our_won": sum(x["right"] for x in ours),
                "our_pct": round(100 * sum(x["right"] for x in ours) / len(ours), 1) if ours else None,
                "our_units": round(sum(x["units"] for x in ours), 1),
                "our_risked": round(sum(x.get("stake", 1) for x in ours), 1),
                "our_staked_units": round(sum(x.get("staked_units", x["units"]) for x in ours), 1),
                "our_roi_pct": round(100 * sum(x["units"] for x in ours) / len(ours), 1) if ours else None,
                "lean_bets": len(leans), "lean_won": sum(x["right"] for x in leans),
                "lean_units": round(sum(x["units"] for x in leans), 1),
                "vs_line": (lambda L, D: {"fights": len(L), "line_right": sum(x["line"]["right"] for x in L),
                                          "model_right": sum(x["pick"]["right"] for x in L),
                                          "line_units": round(sum(x["line"]["units"] or 0 for x in L), 1),
                                          "model_units": round(sum(x["pick"]["units"] or 0 for x in L), 1),
                                          "disagree": len(D), "disagree_model_right": sum(x["pick"]["right"] for x in D),
                                          "disagree_model_units": round(sum(x["pick"]["units"] or 0 for x in D), 1),
                                          "disagree_line_expected": round(100 * sum(1 - x["line"]["p_fav"] for x in D) / len(D), 1) if D else None})(
                    [r for r in rs if r.get("line") and r.get("pick")], [r for r in rs if r.get("line") and r.get("pick") and r["line"]["agree"] is False]),
                "tiers": {t: (lambda q: {"picks": len(q), "right": sum(x["right"] for x in q),
                                         "pct": round(100 * sum(x["right"] for x in q) / len(q), 1) if q else None})(
                              [x for x in picks if x.get("tier") == t]) for t in ("High", "Medium", "Low")}}
    rows = [r for r in rows if r["date"] >= RECORD_FROM]   # the official record starts here
    years = sorted({r["date"][:4] for r in rows if r["pick"]}, reverse=True)
    curve, fu, su = [], 0.0, 0.0   # cumulative our-picks units after each card, flat and staked
    for d in sorted({r["date"] for r in rows if r.get("our")}):
        for r in rows:
            if r["date"] == d and r.get("our"):
                fu += r["our"]["units"]
                su += r["our"].get("staked_units", r["our"]["units"])
        curve.append([d, round(fu, 2), round(su, 2)])
    return {"from": RECORD_FROM, "curve": curve, "all": summary(rows), "since": summary(rows),
            "periods": [{"label": lbl, **summary([r for r in rows if a <= r["date"] < b])}
                        for lbl, a, b in (("2020-22", "2020", "2023"), ("2023 on", "2023", "2100"))],
            "years": [{"year": y, **summary([r for r in rows if r["date"].startswith(y)])} for y in years],
            "edge": EDGE}


def style_label(st, win_methods, wins):
    """Striker, Wrestler, Grappler or Balanced: from fight stats when we have them,
    otherwise from how the fighter wins."""
    ko, sub = win_methods.get("KO", 0), win_methods.get("SUB", 0)
    if st and st.get("minutes", 0) >= 10:
        if (st.get("takedowns_per_15") or 0) >= 1.8 or (st.get("control_time_share") or 0) >= 0.22:
            return "Wrestler"
        if (st.get("submission_attempts_per_15") or 0) >= 0.9 or (wins >= 3 and sub / wins >= 0.4):
            return "Grappler"
        if (st.get("sig_strikes_landed_per_min") or 0) >= 4.0 or (wins >= 3 and ko / wins >= 0.5):
            return "Striker"
        return "Balanced"
    if wins >= 3 and sub / wins >= 0.4:
        return "Grappler"
    if wins >= 3 and ko / wins >= 0.5:
        return "Striker"
    return "Balanced" if wins >= 3 else None


def splits(g, labels):
    """How a fighter has done against each style, stance, reach and in five-rounders."""
    g = g[g["result"].isin(["W", "L", "D"])]
    def rec(d):
        return {"w": int((d["result"] == "W").sum()), "l": int((d["result"] == "L").sum()), "d": int((d["result"] == "D").sum())}
    opp_style = g["opp"].map(lambda n: labels.get(norm(n)))
    out = {"vs_style": {k: rec(g[opp_style == k]) for k in ["Striker", "Wrestler", "Grappler", "Balanced"] if (opp_style == k).any()},
           "vs_stance": {k: rec(g[g["opp_stance"] == k]) for k in ["Orthodox", "Southpaw", "Switch"] if (g["opp_stance"] == k).any()}}
    diff = g["reach"] - g["opp_reach"]
    out["vs_reach"] = {"longer": rec(g[diff <= -5]), "similar": rec(g[diff.abs() < 5]), "shorter": rec(g[diff >= 5])}
    five = g[pd.to_numeric(g["rounds"], errors="coerce") == 5]
    if len(five):
        out["five_rounds"] = rec(five)
    return out


_WIN = None


def winning_counts(slug_, bout, on_a):
    """Picks by analysts with a winning record only (expert_model.py decides who qualifies)."""
    global _WIN
    if _WIN is None:
        w = read("expert_consensus_winning.csv")
        _WIN = {(r.slug, r.bout): r for r in w.itertuples()} if not w.empty else {}
    r = _WIN.get((slug_, bout))
    if r is None:
        return {"win_a": 0, "win_b": 0}
    return {"win_a": int(r.win_a if on_a else r.win_b), "win_b": int(r.win_b if on_a else r.win_a)}


_PICKS = _REC = None


def analyst_picks(slug_, bout, on_a):
    """Every analyst's pick on a bout (SplitPicks), with their overall record, for display.
    side is 'a' or 'b' in the site's orientation; winning = counts toward the winning-analyst consensus."""
    global _PICKS, _REC
    if _PICKS is None:
        p = read("expert_picks.csv")
        _PICKS = {k: g for k, g in p.groupby(["slug", "bout"])} if not p.empty else {}
        _REC = {}
        ef = os.path.join(SITE, "data", "experts.json")
        if os.path.exists(ef):
            _REC = {r["analyst"]: r for r in json.load(open(ef)).get("analysts", [])}
        mt = os.path.join(SITE, "data", "model_test.json")
        win = set(json.load(open(mt)).get("winning_analysts", [])) if os.path.exists(mt) else set()
        for k, r in _REC.items():
            r["_winning"] = k in win
    g = _PICKS.get((slug_, bout))
    if g is None:
        return []
    out = []
    for r in g.itertuples():
        side_a = norm(r.pick) == norm(r.a)
        rec = _REC.get(r.analyst, {})
        out.append({"name": r.analyst, "side": "a" if side_a == on_a else "b",
                    "conf": r.confidence if isinstance(r.confidence, str) else None,
                    "method": r.method if isinstance(r.method, str) else None,
                    "record": f"{rec['won']}-{rec['bets'] - rec['won']}" if rec else None,
                    "units": rec.get("units"), "winning": bool(rec.get("_winning"))})
    order = {"High": 0, "Med": 1, "Low": 2}
    return sorted(out, key=lambda x: (not x["winning"], order.get(x["conf"], 3), -(x["units"] or -999)))


def expert_lookup():
    """Expert consensus per bout (SplitPicks), keyed by (date, pair)."""
    c = read("expert_consensus.csv")
    out = {}
    for r in c.itertuples():
        for d in pd.date_range(pd.Timestamp(r.date) - pd.Timedelta(days=1), periods=3).strftime("%Y-%m-%d"):
            out[(d, frozenset((norm(r.a), norm(r.b))))] = r
    return out



def movers(src):
    """Leaderboards for the Movers page: last card's rating changes, the last 90 days, young risers,
    win streaks, finishers and peak ratings. Active means a UFC fight in the last 18 months."""
    if not src:
        return {}
    latest = max(r["last_fight"] for r in src if r["last_fight"])
    d0 = pd.Timestamp(latest)
    active = [r for r in src if r["last_fight"] and pd.Timestamp(r["last_fight"]) >= d0 - pd.Timedelta(days=548)]
    pick = lambda r, **x: {"name": r["name"], "slug": r["slug"], "espn_id": r["espn_id"], "rating": r["rating"],
                           "weight_class": r["weight_class"], **x}

    def at(hist, day):   # rating as of a date, from the history (None if no fight by then)
        v = None
        for d, x in hist:
            if d <= day:
                v = x
        return v
    card = []
    for r in src:
        if r["last_fight"] == latest and r["last"]:
            before = r["last"].get("rating_before")
            card.append(pick(r, before=before, change=None if before is None else r["rating"] - before,
                             result=r["last"].get("result"), opp=r["last"].get("opp"), opp_slug=r["last"].get("opp_slug"),
                             finish=r["last"].get("finish"), event=r["last"].get("event"), event_slug=r["last"].get("event_slug")))
    card.sort(key=lambda x: -(x["change"] if x["change"] is not None else 0))
    cut = (d0 - pd.Timedelta(days=90)).strftime("%Y-%m-%d")
    win = []
    for r in active:
        old = at(r["hist"], cut)
        if old is not None and r["last_fight"] > cut:
            win.append(pick(r, change=r["rating"] - old, was=old))
    win.sort(key=lambda x: -x["change"])
    rising = sorted([pick(r, age=r["age"], record=r["record"]) for r in active
                     if r["age"] and r["age"] <= 27 and r["wins"] >= 2], key=lambda x: -x["rating"])[:10]
    streaks = sorted([pick(r, streak=r["streak"], record=r["record"]) for r in active if (r["streak"] or 0) >= 3],
                     key=lambda x: (-x["streak"], -x["rating"]))[:10]
    finishers = sorted([pick(r, finish_rate=r["finish_rate"], wins=r["wins"]) for r in active
                        if r["wins"] >= 6 and r["finish_rate"] is not None], key=lambda x: (-x["finish_rate"], -x["wins"]))[:10]
    peaks = sorted([pick(r, peak=r["peak"]) for r in src if r["peak"]], key=lambda x: -x["peak"])[:10]
    ev = card[0] if card else {}
    return {"as_of": latest, "event": ev.get("event"), "event_slug": ev.get("event_slug"), "card": card,
            "gainers": win[:10], "droppers": sorted(win, key=lambda x: x["change"])[:10],
            "rising": rising, "streaks": streaks, "finishers": finishers, "peaks": peaks}

def main():
    fights = read("fights.csv")
    fights = fights[fights["winner"].isin(["a", "b", "draw", "nc"])].copy()
    fights["bout_order"] = pd.to_numeric(fights.get("bout_order"), errors="coerce").fillna(99)
    fights = fights.sort_values(["date", "bout_order"], kind="stable").reset_index(drop=True)
    fights = ratings_through(fights)
    model = read("model_history.csv")
    mp = dict(zip(model["fight_id"], model["p"])) if not model.empty else {}
    fp = dict(zip(model["fight_id"], model["p_blend"])) if "p_blend" in model else {}
    fp = {k: v for k, v in fp.items() if v == v}
    log = read("pick_log.csv")
    if not log.empty:   # live predictions made before each fight take precedence
        mp.update(dict(zip(log["fight_id"], log["p_model"])))
        fp.update({k: v for k, v in zip(log["fight_id"], log["p_final"]) if v == v})
    ids, recs, ev_names = espn_lookup()
    styles = style_stats(read("fight_stats.csv"))
    experts = expert_lookup()
    profiles = read("fighter_profiles.csv")
    dob = {norm(n): d for n, d in zip(profiles.get("name", []), profiles.get("dob", []))} if not profiles.empty else {}

    # ---- events, with the model's track record ----
    events_index, graded_rows = [], []
    from config import LEDGER_FROM
    locked = {}
    led = read("ledger.csv")
    for r_ in (led.to_dict("records") if not led.empty else []):
        locked[(r_["date"], frozenset((norm(r_["a"]), norm(r_["b"]))))] = r_
    from config import OUR_PICKS_SKIP_BOTH_DEBUT as SKIP_BOTH_DEBUT
    first_fight = pd.concat([fights[["date", "a"]].rename(columns={"a": "n"}), fights[["date", "b"]].rename(columns={"b": "n"})]) \
        .groupby("n")["date"].min().to_dict()
    fights["event_name"] = [e if isinstance(e, str) and e else ev_names.get(d, "") for e, d in zip(fights["event"], fights["date"])]
    moves = line_moves()
    ours_by = {}   # fighter -> how our picks on them have done (the official record, since RECORD_FROM)
    for (date, ), card in fights.groupby(["date"], sort=False):
        name = next((n for n in card["event_name"] if n), "") or "UFC card"
        loc = next((l for l in card["location"] if isinstance(l, str) and l), "")
        es = f"{date}-{slug(name)}"
        bouts, fav_right = [], 0
        rec = {"picks": 0, "right": 0, "bets": 0, "units": 0.0, "value_bets": 0, "value_won": 0, "value_units": 0.0,
               "our_bets": 0, "our_won": 0, "our_units": 0.0, "our_staked": 0.0}
        g0 = len(graded_rows)
        for f in card.itertuples():
            p, pf = mp.get(f.fight_id), fp.get(f.fight_id)
            fair = no_vig(f.odds_a, f.odds_b) if pd.notna(f.odds_a) and pd.notna(f.odds_b) else None
            fair = float(fair) if fair is not None and fair == fair else None
            ex = experts.get((date, frozenset((norm(f.a), norm(f.b)))))
            exp = None
            if ex is not None:
                on_a = norm(ex.a) == norm(f.a)
                exp = {"picks_a": int(ex.picks_a if on_a else ex.picks_b), "picks_b": int(ex.picks_b if on_a else ex.picks_a),
                       "high_a": int(ex.high_a if on_a else ex.high_b), "high_b": int(ex.high_b if on_a else ex.high_a),
                       "url": None}
                exp.update(winning_counts(ex.slug, ex.bout, on_a))
                exp["analysts"] = analyst_picks(ex.slug, ex.bout, on_a)
            pick = value = our = None
            lean = expert_lean(fair, exp["picks_a"], exp["picks_b"]) if exp else None
            if f.winner in ("a", "b"):
                won_a = f.winner == "a"
                if fair is not None:
                    fav_right += int((fair > 0.5) == won_a)
                best = pf if pf is not None else p   # our final chance (model + line) where we have it
                if best is not None or lean:   # our predicted winner, bet at its moneyline
                    on_a = winner_side(best, fair, lean) == "a"   # value side in a coin flip, then an expert lean
                    right = on_a == won_a
                    o = f.odds_a if on_a else f.odds_b
                    u = (float(payout(o)) if right else -1.0) if pd.notna(o) else None
                    pick = {"side": "a" if on_a else "b", "right": right, "odds": num(o),
                            "units": round(u, 2) if u is not None else None, "lean": bool(lean), "tier": tier(best)}
                    rec["picks"] += 1
                    rec["right"] += int(right)
                    if u is not None:
                        rec["bets"] += 1
                        rec["units"] += u
                ours = our_side(pf, fair, f.odds_a, f.odds_b) if pf is not None and fair is not None else None
                from_experts = False
                if not ours and lean and LEAN_AS_PICK:   # expert lean fills in where the model has no our pick
                    ours, from_experts = lean, True
                passed = None
                if ours and LINE_MOVE_AGAINST is not None:   # line moved against our side, open -> close: pass
                    mv = moves.get(f"{f.date}|{wnorm(f.a)}|{wnorm(f.b)}")
                    if mv is None:
                        mv = moves.get(f"{f.date}|{wnorm(f.b)}|{wnorm(f.a)}")
                        mv = -mv if mv is not None else None
                    if mv is not None and ((ours == "a" and mv < -LINE_MOVE_AGAINST) or (ours == "b" and mv > LINE_MOVE_AGAINST)):
                        passed, ours = ours, None
                if ours and SKIP_BOTH_DEBUT and first_fight.get(f.a) == f.date and first_fight.get(f.b) == f.date:
                    ours = None   # both making their UFC debut: no our pick (config.OUR_PICKS_SKIP_BOTH_DEBUT)
                if ours:   # our pick, as on the live card
                    right = (ours == "a") == won_a
                    o = f.odds_a if ours == "a" else f.odds_b
                    u = float(payout(o)) if right else -1.0
                    st = stake(float(o), None if from_experts else ((pf - fair) if ours == "a" else (fair - pf)))
                    if from_experts:
                        st = round(st * ANALYST_STAKE, 2)   # analyst picks: config.ANALYST_STAKE of the stake
                    our = {"side": ours, "right": right, "odds": num(o), "units": round(u, 2), "from_experts": from_experts,
                           "stake": st, "staked_units": round(st * u, 2)}
                    rec["our_bets"] += 1
                    rec["our_won"] += int(right)
                    rec["our_units"] += u
                    rec["our_staked"] += st * u
                if pf is not None and fair is not None and abs(pf - fair) > EDGE:   # value pick, as on the live card
                    on_a = pf > fair
                    right = on_a == won_a
                    o = f.odds_a if on_a else f.odds_b
                    u = float(payout(o)) if right else -1.0
                    value = {"side": "a" if on_a else "b", "right": right, "odds": num(o), "units": round(u, 2),
                             "edge": round(abs(pf - fair), 3)}
                    rec["value_bets"] += 1
                    rec["value_won"] += int(right)
                    rec["value_units"] += u
                graded_rows.append({"date": date, "pick": pick, "value": value, "our": our,
                                    "line": line_call(fair, f.winner, f.odds_a, f.odds_b, pick["side"] if pick else None)})
            bouts.append({"a": f.a, "b": f.b, "a_slug": slug(f.a), "b_slug": slug(f.b),
                          "a_id": ids.get(norm(f.a)), "b_id": ids.get(norm(f.b)),
                          "weight_class": f.weight_class if isinstance(f.weight_class, str) else "",
                          "rounds": num(f.rounds), "winner": f.winner, "finish": f.finish if isinstance(f.finish, str) else None,
                          "round": num(f.end_round), "odds_a": num(f.odds_a), "odds_b": num(f.odds_b),
                          "line_p_a": round(fair, 3) if fair is not None else None,
                          "model_p_a": round(float(p), 3) if p is not None else None,
                          "final_p_a": round(float(pf), 3) if pf is not None else None,
                          "model_pick": pick, "value_pick": value, "our_pick": our, "expert_lean": lean,
                          "rating_a": num(f.pre_a), "rating_b": num(f.pre_b), "experts": exp,
                          **({"passed": passed} if passed else {})})
        if date >= LEDGER_FROM and locked:   # live-record cards: the picks locked before each fight, not a regrade
            hit = 0
            for k, b in enumerate(bouts):
                L = locked.get((date, frozenset((norm(b["a"]), norm(b["b"])))))
                if L is None or b["winner"] not in ("a", "b", "draw", "nc"):
                    continue
                if b["winner"] in ("draw", "nc"):   # a push: our pick shows, stake back, not a bet
                    sd = "a" if isinstance(L.get("our_pick"), str) and norm(L.get("our_pick")) == norm(b["a"]) else \
                        "b" if isinstance(L.get("our_pick"), str) and norm(L.get("our_pick")) == norm(b["b"]) else None
                    b.pop("passed", None)
                    if sd:
                        b["our_pick"] = {"side": sd, "right": None, "push": True, "odds": num(L.get("our_odds")), "units": 0.0,
                                         "from_experts": L.get("our_source") == "experts", "stake": num(L.get("stake"), 2), "staked_units": 0.0}
                    continue
                hit += 1
                b.pop("passed", None)   # live cards show what was locked
                side = lambda n: "a" if isinstance(n, str) and norm(n) == norm(b["a"]) else "b" if isinstance(n, str) and norm(n) == norm(b["b"]) else None
                def mk(n, o, u):
                    sd = side(n)
                    return None if sd is None else {"side": sd, "right": sd == b["winner"], "odds": num(o), "units": round(float(u), 2) if u == u and u is not None else None}
                b["model_pick"] = mk(L.get("model_pick"), L.get("model_odds"), L.get("model_units"))
                if b["model_pick"]:
                    b["model_pick"]["tier"] = tier(b.get("final_p_a"))
                    b["model_pick"]["lean"] = isinstance(L.get("expert_lean"), str) and L.get("model_pick") == L.get("expert_lean")
                b["value_pick"] = mk(L.get("value_pick"), L.get("value_odds"), L.get("value_units"))
                b["our_pick"] = mk(L.get("our_pick"), L.get("our_odds"), L.get("our_units"))
                if b["our_pick"]:
                    b["our_pick"].update({"from_experts": L.get("our_source") == "experts", "stake": num(L.get("stake"), 2),
                                          "staked_units": num(L.get("our_staked_units"), 2)})
            if hit:
                rec = {"picks": 0, "right": 0, "bets": 0, "units": 0.0, "value_bets": 0, "value_won": 0, "value_units": 0.0,
                       "our_bets": 0, "our_won": 0, "our_units": 0.0, "our_staked": 0.0, "locked": True}
                for b in bouts:
                    m_, v_, o_ = b["model_pick"], b["value_pick"], b["our_pick"]
                    if m_:
                        rec["picks"] += 1; rec["right"] += int(m_["right"])
                        if m_["units"] is not None:
                            rec["bets"] += 1; rec["units"] += m_["units"]
                    if v_:
                        rec["value_bets"] += 1; rec["value_won"] += int(v_["right"]); rec["value_units"] += v_["units"] or 0
                    if o_ and o_.get("push"):
                        rec["our_pushes"] = rec.get("our_pushes", 0) + 1
                    elif o_:
                        rec["our_bets"] += 1; rec["our_won"] += int(o_["right"]); rec["our_units"] += o_["units"] or 0
                        rec["our_staked"] += o_.get("staked_units") or 0
                graded_rows[g0:] = [{"date": date, "pick": b["model_pick"], "value": b["value_pick"], "our": b["our_pick"],
                                     "line": line_call(b.get("line_p_a"), b["winner"], b.get("odds_a"), b.get("odds_b"),
                                                       b["model_pick"]["side"] if b["model_pick"] else None)}
                                    for b in bouts if b["winner"] in ("a", "b")]
        if date >= RECORD_FROM:
            for b_ in bouts:
                o_ = b_.get("our_pick")
                if o_ and not o_.get("push") and b_.get("winner") in ("a", "b") and o_.get("side") in ("a", "b"):
                    sd = o_["side"]
                    x_ = ours_by.setdefault(b_[sd], {"name": b_[sd], "slug": b_.get(f"{sd}_slug"), "espn_id": b_.get(f"{sd}_id"),
                                                     "bets": 0, "won": 0, "units": 0.0, "staked": 0.0, "risked": 0.0, "last_pick": None})
                    x_["bets"] += 1; x_["won"] += int(bool(o_.get("right")))
                    x_["units"] += o_.get("units") or 0; x_["staked"] += o_.get("staked_units") or 0; x_["risked"] += o_.get("stake") or 0
                    x_["last_pick"] = max(x_["last_pick"] or "", date)
        rec["units"], rec["value_units"], rec["our_units"] = round(rec["units"], 2), round(rec["value_units"], 2), round(rec["our_units"], 2)
        rec["our_staked"] = round(rec["our_staked"], 2)
        main = f"{bouts[0]['a']} vs {bouts[0]['b']}"
        write(f"events/{es}.json", {"slug": es, "name": name, "date": date, "location": loc, "bouts": bouts,
                                    "record": rec, "model_right": rec["right"], "graded": rec["picks"],
                                    "favorites_right": fav_right})
        events_index.append({"slug": es, "name": name, "date": date, "location": loc, "bouts": len(bouts), "main": main,
                             "main_a": bouts[0]["a"], "main_b": bouts[0]["b"], "main_ids": [bouts[0]["a_id"], bouts[0]["b_id"]],
                             "record": rec, "model_right": rec["right"], "graded": rec["picks"]})
    events_index.sort(key=lambda e: e["date"], reverse=True)
    write("events/index.json", events_index)
    write("model_record.json", track_record(graded_rows))
    # every graded fight since the record starts, compact, for the Record page's timeframe filters
    from config import LEDGER_FROM
    rr = []
    ob = [dict(x, units=round(x["units"], 2), staked=round(x["staked"], 2), risked=round(x["risked"], 2)) for x in ours_by.values()]
    write("profit_ours.json", sorted(ob, key=lambda x: -x["staked"]))   # most profitable fighters to have picked
    for r in graded_rows:
        if r["date"] < RECORD_FROM or not r.get("pick"):
            continue
        m_, o_, v_ = r["pick"], r.get("our"), r.get("value")
        rr.append([r["date"], (m_.get("tier") or "?")[0], int(m_["right"]), m_["units"],
                   [int(o_["right"]), o_["units"], o_.get("staked_units", o_["units"]), o_.get("stake", 1), int(bool(o_.get("from_experts")))] if o_ else None,
                   [int(v_["right"]), v_["units"]] if v_ else None,
                   [int(r["line"]["right"]), r["line"]["units"], int(bool(r["line"]["agree"]))] if r.get("line") else None])
    write("record_rows.json", {"from": RECORD_FROM, "live_from": LEDGER_FROM,
                               "cols": ["date", "tier", "model_right", "model_units", "our", "value", "line"], "rows": rr})

    # ---- fighters ----
    long = []
    for s, o in (("a", "b"), ("b", "a")):
        d = fights.rename(columns={s: "name", o: "opp", f"pre_{s}": "before", f"post_{s}": "after",
                                   f"rd_{s}": "rd", f"odds_{s}": "odds", f"height_{s}": "height",
                                   f"reach_{s}": "reach", f"stance_{s}": "stance", f"age_{s}": "age"})
        d["result"] = np.select([d["winner"] == s, d["winner"] == o, d["winner"] == "draw"], ["W", "L", "D"], "NC")
        d["side"] = s
        d["opp_stance"], d["opp_reach"] = fights[f"stance_{o}"], fights[f"reach_{o}"]
        d["opp_before"] = fights[f"pre_{o}"]
        long.append(d[["date", "fight_id", "event_name", "name", "opp", "result", "method", "finish", "end_round",
                       "weight_class", "before", "after", "rd", "odds", "height", "reach", "stance", "age", "title", "side",
                       "opp_stance", "opp_reach", "rounds", "opp_before"]])
    long = pd.concat(long).sort_values(["date"], kind="stable")
    # each fighter's UFC record going into every fight (for opponents in fight histories)
    rec_before = {}
    for name, g in long.groupby("name", sort=False):
        w_ = l_ = d_ = 0
        for r_ in g.itertuples():
            rec_before[(norm(name), r_.fight_id)] = f"{w_}-{l_}" + (f"-{d_}" if d_ else "")
            w_ += r_.result == "W"; l_ += r_.result == "L"; d_ += r_.result == "D"
    # who has held a UFC title (won a title fight), and the percentile base for the style radar
    holders = set(long[(long["title"].fillna(False).astype(bool)) & (long["result"] == "W")]["name"].map(norm))
    RADAR = [("Striking", "sig_strikes_landed_per_min", 1), ("Defense", "sig_strikes_absorbed_per_min", -1),
             ("Power", "knockdowns_per_15", 1), ("Wrestling", "takedowns_per_15", 1), ("Takedown D", "takedown_defense", 1),
             ("Control", "control_time_share", 1), ("Submissions", "submission_attempts_per_15", 1), ("Durability", "_durability", 1)]
    dur = {}
    for name, g in long.groupby("name", sort=False):
        n_ = len(g)
        stopped = int(((g["result"] == "L") & g["method"].isin(["KO", "SUB"])).sum())
        dur[norm(name)] = (1 - stopped / n_) if n_ >= 3 else None
    base = {}
    for lab, key, sgn in RADAR:
        vals = [(dur.get(kk) if key == "_durability" else (v or {}).get(key)) for kk, v in styles.items()
                if (v or {}).get("fights_with_stats", 0) >= 3]
        base[lab] = np.sort(np.array([x for x in vals if x is not None and x == x], dtype=float))
    def radar(k):
        st = styles.get(k) or {}
        if st.get("fights_with_stats", 0) < 3:
            return None
        out = {}
        for lab, key, sgn in RADAR:
            x = dur.get(k) if key == "_durability" else st.get(key)
            b = base[lab]
            if x is None or x != x or not len(b):
                out[lab] = None
                continue
            lo, hi = np.searchsorted(b, x, "left"), np.searchsorted(b, x, "right")
            pctl = (lo + hi) / 2 / len(b)
            out[lab] = int(round(100 * (pctl if sgn > 0 else 1 - pctl)))
        return out
    def highlights(g, hist):
        w = g[g["result"] == "W"]
        out = {}
        if len(w) and w["opp_before"].notna().any():
            b_ = w.loc[w["opp_before"].idxmax()]
            out["best_win"] = {"opp": b_["opp"], "opp_slug": slug(b_["opp"]), "opp_rating": num(b_["opp_before"]), "date": b_["date"],
                               "method": b_["finish"] if isinstance(b_["finish"], str) else b_["method"]}
        up = w[w["odds"] > 0]
        if len(up):
            u_ = up.loc[up["odds"].idxmax()]
            out["upset"] = {"opp": u_["opp"], "opp_slug": slug(u_["opp"]), "odds": num(u_["odds"]), "date": u_["date"]}
        hr = w[(w["opp_before"] - w["before"]) >= 30].assign(gap=lambda d: d["opp_before"] - d["before"]).sort_values("gap", ascending=False)
        out["higher_rated"] = {"count": int(len(hr)), "top": [{"opp": r_.opp, "opp_slug": slug(r_.opp), "gap": num(r_.gap)} for r_ in hr.head(3).itertuples()]}
        vc = g[g["opp"].map(norm).isin(holders) & g["result"].isin(["W", "L"])]
        if len(vc):
            per = vc.groupby("opp")["result"].agg(lambda x: f"{(x == 'W').sum()}-{(x == 'L').sum()}")
            out["vs_champs"] = {"won": int((vc["result"] == "W").sum()), "lost": int((vc["result"] == "L").sum()),
                                "opponents": [{"opp": o_, "opp_slug": slug(o_), "record": r_} for o_, r_ in per.items()][:6]}
        return out
    labels = {}
    for name, g in long.groupby("name", sort=False):
        w = g[g["result"] == "W"]
        labels[norm(name)] = style_label(styles.get(norm(name)), w["method"].value_counts().to_dict(), len(w))
    index, grap_all, mv_src, profit_src = [], {}, [], []
    gsrc = grappling_sources()
    today = dt.date.today()
    for name, g in long.groupby("name", sort=False):
        k = norm(name)
        last = g.iloc[-1]
        res = g["result"].value_counts()
        wins, losses = g[g["result"] == "W"], g[g["result"] == "L"]
        by = lambda d: {m: int((d["method"] == m).sum()) for m in ("KO", "SUB", "DEC")}
        streak = 0
        for r in reversed(g["result"].tolist()):
            if r not in ("W", "L"):
                continue
            if streak == 0 or (r == "W") == (streak > 0):
                streak += 1 if r == "W" else -1
            else:
                break
        age = None
        if isinstance(dob.get(k), str):
            age = int((pd.Timestamp(today) - pd.Timestamp(dob[k])).days // 365.25)
        elif g["age"].notna().any():   # last known age, carried forward to today
            ka = g[g["age"].notna()].iloc[-1]
            age = int(ka["age"] + (pd.Timestamp(today) - pd.Timestamp(ka["date"])).days // 365.25)
        hist = []
        for r in g.iloc[::-1].itertuples():
            p = mp.get(r.fight_id)
            if p is not None and r.side == "b":
                p = 1 - p
            hist.append({"date": r.date, "event": r.event_name or "", "event_slug": f"{r.date}-{slug(r.event_name or 'UFC card')}",
                         "opp": r.opp, "opp_slug": slug(r.opp), "result": r.result,
                         "finish": r.finish if isinstance(r.finish, str) else None, "round": num(r.end_round),
                         "weight_class": r.weight_class if isinstance(r.weight_class, str) else "",
                         "odds": num(r.odds), "model_p": round(float(p), 3) if p is not None else None,
                         "rating_before": num(r.before), "rating_after": num(r.after), "title": bool(r.title),
                         "opp_rating": num(r.opp_before), "opp_record": rec_before.get((norm(r.opp), r.fight_id))})
        prof = {
            "name": name, "slug": slug(name), "espn_id": ids.get(k), "pro_record": recs.get(k),
            "ufc_record": f"{res.get('W', 0)}-{res.get('L', 0)}-{res.get('D', 0)}" + (f" ({res.get('NC')} NC)" if res.get("NC") else ""),
            "wins_by": by(wins), "losses_by": by(losses), "streak": streak,
            "rating": num(last["after"]), "rd": num(last["rd"]), "peak_rating": num(g["after"].max()),
            "height_cm": num(g["height"].dropna().iloc[-1], 1) if g["height"].notna().any() else None,
            "reach_cm": num(g["reach"].dropna().iloc[-1], 1) if g["reach"].notna().any() else None,
            "stance": g["stance"].dropna().iloc[-1] if g["stance"].notna().any() else None,
            "age": age, "weight_class": last["weight_class"] if isinstance(last["weight_class"], str) else "",
            "first_fight": g["date"].iloc[0], "last_fight": last["date"],
            "title_fights": int(g["title"].fillna(False).astype(bool).sum()),
            "finish_rate": round((wins["method"].isin(["KO", "SUB"])).mean(), 3) if len(wins) else None,
            "style": styles.get(k), "style_label": labels.get(k),
            "grappling": grappling(g, losses, gsrc.get(k, {})),
            "splits": splits(g, labels),
            "rating_history": [[d, num(r)] for d, r in zip(g["date"], g["after"])],
            "radar": radar(k), "highlights": highlights(g, hist), "held_title": k in holders,
            "fights": hist,
        }
        write(f"fighters/{prof['slug']}.json", prof)
        if prof["grappling"]["flags"]:
            grap_all[prof["slug"]] = [f["flag"] for f in prof["grappling"]["flags"]]
        # KO power: 3+ UFC fights and KO/TKO wins in 40%+ of them. A label only; it doesn't change picks.
        # (Dec 2026 test, 2014-26: such underdogs at +100 to +185 won 47.6% vs the line's 42.2%; tracked, not bet.)
        kow = sum(1 for h_ in hist if h_.get("result") == "W" and str(h_.get("finish") or "").startswith("KO"))
        if len(hist) >= 3 and kow / len(hist) >= 0.40:
            grap_all.setdefault(prof["slug"], []).append(f"KO power:{kow}/{len(hist)}")
        index.append({"name": name, "slug": prof["slug"], "espn_id": prof["espn_id"], "record": prof["ufc_record"],
                      "rating": prof["rating"], "weight_class": prof["weight_class"], "last_fight": prof["last_fight"],
                      "peak": prof["peak_rating"], "peak_date": g.loc[g["after"].idxmax(), "date"] if len(g) else None,
                      "ufc_fights": int(len(g)), "titles": prof["title_fights"], "held_title": prof["held_title"]})
        # betting record: 1u on this fighter in every UFC fight with a closing line (draws and no contests left out)
        bet = [h_ for h_ in hist if h_.get("odds") is not None and h_.get("result") in ("W", "L")]
        if bet:
            pu = [payout(float(h_["odds"])) if h_["result"] == "W" else -1.0 for h_ in bet]
            profit_src.append({"name": name, "slug": prof["slug"], "espn_id": prof["espn_id"], "weight_class": prof["weight_class"],
                               "last_fight": prof["last_fight"], "bets": len(bet), "won": sum(1 for h_ in bet if h_["result"] == "W"),
                               "units": round(sum(pu), 2), "roi": round(100 * sum(pu) / len(bet), 1),
                               "dog_wins": sum(1 for h_ in bet if h_["result"] == "W" and float(h_["odds"]) > 0),
                               "avg_odds": round(sum(float(h_["odds"]) for h_ in bet) / len(bet))})
        mv_src.append({"name": name, "slug": prof["slug"], "espn_id": prof["espn_id"], "rating": prof["rating"],
                       "peak": prof["peak_rating"], "age": prof["age"], "streak": prof["streak"], "record": prof["ufc_record"],
                       "finish_rate": prof["finish_rate"], "weight_class": prof["weight_class"], "last_fight": prof["last_fight"],
                       "wins": int(sum(1 for h_ in hist if h_.get("result") == "W")),
                       "hist": prof["rating_history"], "last": hist[0] if hist else None})
    index.sort(key=lambda x: -(x["rating"] or 0))
    write("movers.json", movers(mv_src))
    write("fighters/index.json", index)
    write("grappling_flags.json", grap_all)   # slug -> flags, for the fight cards
    profit_src.sort(key=lambda x: -x["units"])
    write("profit.json", [x for x in profit_src if x["bets"] >= 3])   # most profitable fighters to bet on
    # freely licensed photos (src/photos.py) and how the site should use them
    from config import PHOTO_MODE
    ph = read("photos_commons.csv")
    photos = {}
    if not ph.empty:
        for r in ph.itertuples():
            photos[slug(r.name)] = {"src": r.thumb, "page": r.page, "author": r.author if isinstance(r.author, str) else "",
                                    "license": r.license, "license_url": r.license_url if isinstance(r.license_url, str) else "",
                                    "name": r.name}
    write("photos.json", {"mode": PHOTO_MODE, "photos": photos})
    # each fighter's country and flag code (src/countries.py), matched by ESPN id, then by name
    co = read("fighter_countries.csv")
    countries = {}
    if not co.empty:
        co = co.dropna(subset=["iso"])
        by_id = {str(i).replace(".0", ""): (c, s) for i, c, s in zip(co["espn_id"], co["country"], co["iso"]) if isinstance(i, (str, float)) and str(i) != "nan"}
        by_name = {slug(n): (c, s) for n, c, s in zip(co["name"], co["country"], co["iso"])}
        for row_ in index:
            hit = by_id.get(str(row_.get("espn_id") or "").replace(".0", "")) or by_name.get(row_["slug"])
            if hit:
                countries[row_["slug"]] = [hit[0], hit[1]]
        for n, c, s in zip(co["name"], co["country"], co["iso"]):   # debutants on the next card
            countries.setdefault(slug(n), [c, s])
    write("countries.json", countries)
    # official UFC rankings (src/ufc_rankings.py): {slug: {"div", "rank" (0 = champion), "p4p"}}
    rk = read("ufc_rankings.csv")
    if not rk.empty:
        from ufc_rankings import english
        rk["division"] = rk["division"].map(english)
    ranks = {}
    if not rk.empty:
        ua = read("ufc_athletes.csv")
        by_ufc = {}   # UFC.com athlete slug -> our slug, from the athlete pages already read
        if not ua.empty and "url" in ua:
            for n, u in zip(ua["name"], ua["url"]):
                m = re.search(r"/athlete/([^/?#]+)", str(u))
                if m:
                    by_ufc[m.group(1)] = slug(n)
        ours = {r_["slug"] for r_ in index}
        def who(name, us):
            s_ = slug(name)
            if s_ in ours:
                return s_
            if isinstance(us, str):
                return by_ufc.get(us) or (us if us in ours else None)
            return None
        for r_ in rk.itertuples():
            s_ = who(r_.name, r_.ufc_slug) or slug(r_.name)
            e = ranks.setdefault(s_, {})
            if "pound" in r_.division.lower():
                e["p4p"] = int(r_.rank)
            elif "div" not in e:
                e["div"], e["rank"] = r_.division, int(r_.rank)
        ranks = {"as_of": str(rk["as_of"].iloc[0]), "fighters": ranks}
    write("ufc_ranks.json", ranks)
    # division averages of the career numbers, for the bars on fighter pages (active fighters, 3+ UFC fights)
    cutoff_ = (dt.date.today() - dt.timedelta(days=730)).isoformat()
    keys_ = ["slpm", "sapm", "str_acc", "str_def", "kd_per15", "td_per15", "td_def", "sub_per15"]
    pool = {}
    for row_ in index:
        fp = os.path.join(OUT, "fighters", row_["slug"] + ".json")
        if row_["last_fight"] < cutoff_ or not os.path.exists(fp):
            continue
        pr = json.load(open(fp))
        g_ = pr.get("grappling") or {}
        if (g_.get("ufc_fights") or 0) < 3 or not pr.get("weight_class"):
            continue
        for k in keys_:
            if g_.get(k) is not None:
                pool.setdefault(pr["weight_class"], {}).setdefault(k, []).append(float(g_[k]))
    write("division_avg.json", {wc: {k: round(float(np.median(v)), 3) for k, v in d.items() if len(v) >= 8}
                                for wc, d in pool.items()})
    # remove pages from earlier runs that no longer exist (renamed cards, merged name spellings)
    import glob
    keep = {"events": {e["slug"] for e in events_index}, "fighters": {f["slug"] for f in index}}
    gone = 0
    for folder, slugs in keep.items():
        for f_ in glob.glob(os.path.join(OUT, folder, "*.json")):
            s_ = os.path.basename(f_)[:-5]
            if s_ != "index" and s_ not in slugs:
                os.remove(f_)
                gone += 1
    print(f"removed {gone} stale pages")
    print(f"site data: {len(index)} fighters, {len(events_index)} past cards")


if __name__ == "__main__":
    main()
