"""Fight-by-fight stats from UFCStats.com (robots.txt allows all): for every UFC fight, each fighter's
knockdowns, significant strikes landed/attempted, total strikes, takedowns landed/attempted, submission
attempts, reversals and control time. These say how a fight was won or lost, not just who won, for the
dominance test (does a rating that knows "won clearly" vs "edged it" predict better?).

Polite: one request at a time with a pause between them, and it resumes from where it stopped.
Writes data/ufcstats_fights.csv (one row per fight) and data/ufcstats_done.txt (event pages finished).

Run:  python src/ufcstats.py [--minutes 300] [--sample]
"""
import argparse, csv, os, re, sys, time
import requests
from bs4 import BeautifulSoup
from common import path

BASE = "http://ufcstats.com"
HEAD = {"User-Agent": "octagon-edge research (personal project; 1 request/sec)"}
PAUSE = 1.0
OUT = path("ufcstats_fights.csv")
DONE = path("ufcstats_done.txt")
COLS = ["date", "event", "fight_url", "f1", "f2", "r1", "r2", "method", "round", "time", "format", "weight_class",
        "kd1", "kd2", "sig1", "sig_att1", "sig2", "sig_att2", "tot1", "tot_att1", "tot2", "tot_att2",
        "td1", "td_att1", "td2", "td_att2", "sub1", "sub2", "rev1", "rev2", "ctrl1", "ctrl2"]
S = requests.Session()


def get(url):
    for k in range(3):
        try:
            r = S.get(url, headers=HEAD, timeout=30)
            time.sleep(PAUSE)
            if r.status_code == 200:
                return BeautifulSoup(r.text, "html.parser")
        except requests.RequestException:
            pass
        time.sleep(5 * (k + 1))
    return None


def txt(el):
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip() if el else ""


def of(s):
    """'45 of 98' -> (45, 98)"""
    m = re.match(r"\s*(\d+)\s+of\s+(\d+)", s or "")
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def secs(s):
    m = re.match(r"\s*(\d+):(\d+)", s or "")
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def events():
    soup = get(f"{BASE}/statistics/events/completed?page=all")
    out = []
    for a in soup.select("a[href*='event-details/']") if soup else []:
        row = a.find_parent("tr")
        d = txt(row.select_one("span.b-statistics__date")) if row else ""
        out.append((a["href"].strip(), txt(a), d))
    return list(dict.fromkeys(out))


def fight_links(event_url):
    soup = get(event_url)
    if not soup:
        return None
    links = [tr.get("data-link") for tr in soup.select("tr.b-fight-details__table-row[data-link]")]
    return [l.strip() for l in links if l and "fight-details" in l]


def fight(url):
    soup = get(url)
    if not soup:
        return None
    people = soup.select("div.b-fight-details__person")
    names = [txt(p.select_one(".b-fight-details__person-name")) for p in people][:2]
    res = [txt(p.select_one(".b-fight-details__person-status")) for p in people][:2]
    info = {}
    for it in soup.select(".b-fight-details__text-item, .b-fight-details__text-item_first"):
        lab = txt(it.select_one(".b-fight-details__label")).rstrip(":").lower()
        val = txt(it).split(":", 1)[-1].strip() if ":" in txt(it) else txt(it)
        if lab:
            info[lab] = val
    wc = txt(soup.select_one(".b-fight-details__fight-title"))
    row = {"fight_url": url, "f1": names[0] if names else "", "f2": names[1] if len(names) > 1 else "",
           "r1": res[0] if res else "", "r2": res[1] if len(res) > 1 else "",
           "method": info.get("method", ""), "round": info.get("round", ""), "time": info.get("time", ""),
           "format": info.get("time format", ""), "weight_class": wc}
    # the totals table: the first table whose header has KD
    for tb in soup.select("table"):
        hdr = [txt(th).lower() for th in tb.select("thead th")]
        if not hdr or "kd" not in hdr:
            continue
        tr = tb.select_one("tbody tr")
        if not tr:
            break
        cells = [[txt(p) for p in td.select("p")] for td in tr.select("td")]
        col = {h: c for h, c in zip(hdr, cells)}
        two = lambda k: (col.get(k) or ["", ""]) + ["", ""]
        kd = two("kd"); sig = two("sig. str."); tot = two("total str."); td = two("td"); sub = two("sub. att"); rev = two("rev."); ctrl = two("ctrl")
        for i in (0, 1):
            n = str(i + 1)
            row["kd" + n] = kd[i]
            row["sig" + n], row["sig_att" + n] = of(sig[i])
            row["tot" + n], row["tot_att" + n] = of(tot[i])
            row["td" + n], row["td_att" + n] = of(td[i])
            row["sub" + n], row["rev" + n], row["ctrl" + n] = sub[i], rev[i], secs(ctrl[i])
        break
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=300)
    ap.add_argument("--sample", action="store_true", help="parse the newest event and print it; write nothing")
    a = ap.parse_args()
    t_end = time.time() + 60 * a.minutes
    ev = events()
    print(f"UFCStats: {len(ev)} completed events listed")
    if a.sample and not ev:
        r = S.get(f"{BASE}/statistics/events/completed?page=all", headers=HEAD, timeout=30)
        print("status", r.status_code, "final url", r.url, "length", len(r.text))
        print(r.text[:1500])
        print("event links seen:", len(re.findall(r"event-details/", r.text)))
        return
    if a.sample:
        url, name, d = ev[0]
        fl = fight_links(url) or []
        print(name, d, len(fl), "fights")
        for u in fl[:2]:
            print(fight(u))
        return
    done = set(open(DONE).read().split()) if os.path.exists(DONE) else set()
    new = not os.path.exists(OUT)
    fo = open(OUT, "a", newline="")
    w = csv.DictWriter(fo, fieldnames=COLS, extrasaction="ignore")
    if new:
        w.writeheader()
    n_ev = n_f = 0
    for url, name, d in ev:          # newest first
        if url in done:
            continue
        if time.time() > t_end:
            break
        fl = fight_links(url)
        if fl is None:
            continue
        rows = [r for r in (fight(u) for u in fl) if r]
        for r in rows:
            r.update(date=d, event=name)
            w.writerow(r)
        fo.flush()
        with open(DONE, "a") as fh:
            fh.write(url + "\n")
        n_ev += 1; n_f += len(rows)
    print(f"UFCStats: {n_ev} events, {n_f} fights added this run; {len(ev) - len(done) - n_ev} events left")


if __name__ == "__main__":
    main()
