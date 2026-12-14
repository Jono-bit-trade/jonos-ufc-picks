"""Fight-by-fight stats from ESPN's public MMA data (the same source as our results and lines): for every
fight in data/espn_history.csv, each fighter's knockdowns, significant and total strikes landed/attempted,
takedowns landed/attempted, reversals, submission attempts and control time. These say how a fight was won
or lost, not just who won, for the dominance test.

(UFCStats.com now shows automated visitors a JavaScript bot check, so it isn't used.)

Polite: one request at a time with a pause, newest fights first, and it resumes where it stopped.
Writes data/espn_fight_stats.csv: one row per fighter per fight.

Run:  python src/espn_stats.py [--minutes 300] [--sample]
"""
import argparse, csv, os, time
import pandas as pd
import requests
from common import path

URL = "https://sports.core.api.espn.com/v2/sports/mma/leagues/ufc/events/{e}/competitions/{c}/competitors/{a}/statistics"
HEAD = {"User-Agent": "octagon-edge research (personal project)"}
PAUSE = 0.5
OUT = path("espn_fight_stats.csv")
# ESPN stat name -> our column (anything else is ignored)
KEEP = {"knockDowns": "kd", "sigStrikesLanded": "sig", "sigStrikesAttempted": "sig_att",
        "totalStrikesLanded": "tot", "totalStrikesAttempted": "tot_att", "takedownsLanded": "td",
        "takedownsAttempted": "td_att", "reversals": "rev", "submissions": "sub", "timeInControl": "ctrl",
        "advances": "adv"}
COLS = ["espn_fight", "espn_event", "athlete", "date", "ok"] + sorted(set(KEEP.values()))
S = requests.Session()


def stats(e, c, a):
    for k in range(3):
        try:
            r = S.get(URL.format(e=int(e), c=int(c), a=int(a)), headers=HEAD, timeout=30)
            time.sleep(PAUSE)
            if r.status_code == 404:
                return {}
            if r.status_code == 200:
                out = {}
                for cat in r.json().get("splits", {}).get("categories", []):
                    for st in cat.get("stats", []):
                        out[st.get("name")] = st.get("value")
                return out
        except (requests.RequestException, ValueError):
            pass
        time.sleep(5 * (k + 1))
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=300)
    ap.add_argument("--sample", action="store_true", help="fetch the newest fight and print every stat name; write nothing")
    a = ap.parse_args()
    h = pd.read_csv(path("espn_history.csv"), low_memory=False)
    h = h[h["espn_event"].notna() & h["espn_fight"].notna()].sort_values("date", ascending=False)
    if a.sample:
        r = h.iloc[0]
        got = stats(r.espn_event, r.espn_fight, r.espn_id_a)
        print("sample", r.date, r.a, "vs", r.b)
        for k, v in (got or {}).items():
            print(f"  {k} = {v}")
        return
    done = set()
    if os.path.exists(OUT):
        d = pd.read_csv(OUT, dtype=str)
        done = set(zip(d["espn_fight"], d["athlete"]))
    new = not os.path.exists(OUT)
    fo = open(OUT, "a", newline="")
    w = csv.DictWriter(fo, fieldnames=COLS, extrasaction="ignore")
    if new:
        w.writeheader()
    t_end, n = time.time() + 60 * a.minutes, 0
    for r in h.itertuples():
        if time.time() > t_end:
            break
        for ath in (r.espn_id_a, r.espn_id_b):
            if pd.isna(ath):
                continue
            key = (str(int(r.espn_fight)), str(int(ath)))
            if key in done:
                continue
            got = stats(r.espn_event, r.espn_fight, ath)
            if got is None:
                continue          # network trouble: try again next run
            row = {"espn_fight": key[0], "espn_event": str(int(r.espn_event)), "athlete": key[1], "date": r.date, "ok": int(bool(got))}
            row.update({KEEP[k]: v for k, v in got.items() if k in KEEP})
            w.writerow(row); done.add(key); n += 1
            if n % 200 == 0:
                fo.flush()
    fo.flush()
    left = sum(1 for r in h.itertuples() for ath in (r.espn_id_a, r.espn_id_b)
               if pd.notna(ath) and (str(int(r.espn_fight)), str(int(ath))) not in done)
    print(f"ESPN stats: {n} fighter-fights added this run; {left} left")


if __name__ == "__main__":
    main()
