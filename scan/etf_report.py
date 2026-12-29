#!/usr/bin/env python3
"""
etf_report.py — build the ETF Strategy Board (snapshot) and Changes pages
from StockScreen daily scan results.

Given a current scan JSON and the previous POST-CLOSE scan JSON, this script:
  * aggregates each tracked ETF's constituents from the scan (buy/sell/watch
    counts, average relative strength vs SPY, Weinstein stage mix),
  * assigns a hypothesis stance (Constructive / Mixed / Bearish) with a
    ratio-dominant rule,
  * computes the day-over-day changeset (new/dropped buys & sells, direct
    buy<->sell flips, ETF stance changes, market-regime & breadth deltas),
  * renders two self-contained HTML pages from templates/.

Live near-term catalysts are NOT fetched here (no network dependency); pass a
catalysts JSON ({"<SYM>": {"text": "...", "label": "...", "url": "..."}}) to
override the built-in static catalyst notes per ETF. Missing entries render as
"scan-derived only".

Usage:
  python3 etf_report.py --current cur.json --previous prev.json \
      --out-dir out/ [--catalysts catalysts.json]

Outputs: out/snapshot.html, out/changes.html

Not financial advice.
"""
import argparse, collections, json, re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent / "templates"

# ---- ETF membership --------------------------------------------------------
SEMIS = {'NVDA','AMAT','KLAC','LRCX','AVGO','AMD','MU','TXN','ADI','MCHP','ON',
         'SWKS','QCOM','INTC','MRVL','NXPI','MPWR','TER','ENTG'}
SOFT  = {'PLTR','CRM','NOW','ADBE','ORCL','SNOW','DDOG','PANW','CRWD','MSFT',
         'INTU','TEAM','WDAY','HUBS','ZS','NET','MDB','SHOP','GTLB'}
REGB  = {'SOFI','FITB','HBAN','RF','KEY','CFG','MTB','ZION','CMA','PNC','USB',
         'TFC','ALLY'}
BIO   = {'REGN','VRTX','GILD','BIIB','MRNA','AMGN','SUPN','INCY','EXEL','ALNY',
         'BMRN','ABBV','DHR'}

# tier, symbol, display name, membership, qualitative thesis, default catalyst, risk
NARR = [
 ("sector","XLK","Technology (sector)",{"sector":"Technology"},
  "The largest buy cohort on the board sits next to an almost-equal set of sells — a genuine internal split, not a clean trend. Leadership has rotated out of chips and into software & networking.",
  {"text":"Software is attempting a recovery while chips sell off hard — the two halves of XLK are pulling in opposite directions.","label":"247WallSt, Dec 5","url":"https://247wallst.com/investing/2026/12/05/chip-stocks-plunge-as-the-sox-falls-6-4-a-day-after-topping-10000/"},
  "Semis are Stage-4 heavy; if that weakness bleeds into the software leaders, the net signal flips negative."),
 ("sector","XLV","Health Care (sector)",{"sector":"Healthcare"},
  "A clean, defensive cohort with a deep watch bench — the kind of steady leadership that tends to shine when breadth is narrow.",
  {"text":"Health care is riding the biotech tape — ETFs rallied into December's medical-conference season on an active catalyst calendar.","label":"Webull / Finviz","url":"https://www.webull.com/news/16029952469853184"},
  "Skewed to 'watch' rather than confirmed buys — leadership is steady but not yet accelerating."),
 ("sector","XLY","Consumer Discretionary (sector)",{"sector":"Consumer Discretionary"},
  "Sharply two-sided: online & travel names are buys while housing-linked names — homebuilders and appliances — are among the very heaviest sells on the board.",
  None,
  "Housing weakness is the dominant internal signal; a rate move could swing the whole group sharply either way."),
 ("sector","XLC","Communication Svcs (sector)",{"sector":"Communication Services"},
  "Megacap-led: a handful of large names carry the group, while legacy-media names sit on the sell side. Watch the Alphabet share classes — they swing the whole group.",
  None,
  "Leadership is concentrated in a couple of megacaps, so it's thin — a single large name turning drags the stance."),
 ("sector","XLF","Financials (sector)",{"sector":"Financials"},
  "The heaviest sell concentration of any sector, with most names in Stage 4 decline. Only the payment networks (V, MA, ICE) are holding up.",
  {"text":"Bank stocks fell into bear-market territory on a record multi-day losing streak as the yield curve flattened ahead of the Fed.","label":"StockAnalysis","url":"https://stockanalysis.com/news/bank-stocks-bear-market-record-losing-streak/"},
  "Payments (V/MA) are decoupling from banks — financials isn't monolithically weak, and a Fed pivot could spark a sharp mean-reversion bounce."),
 ("sector","XLE","Energy (sector)",{"sector":"Energy"},
  "Positive relative strength but Stage-3 topping is heavy — the kind of strength that may be maturing rather than just beginning.",
  None,
  "The topping-stage cluster means momentum could be rolling over despite the positive RS."),
 ("sector","XLI","Industrials (sector)",{"sector":"Industrials"},
  "A net-negative tilt with a large 'watch' bucket, so direction is genuinely unresolved. Transports & machinery lead the sells — classic late-cycle caution.",
  None,
  "If the watch names resolve downward, a soft tilt becomes a clear bear read."),
 ("theme","IGV","Software (theme)",{"tickers":SOFT},
  "The strongest relative-strength cohort on the board, with broad leadership — platform, security and commerce names participating rather than one name carrying it.",
  {"text":"A 'SaaS recovery' narrative is building after a rough year, though IGV still sits below its high — the rebound is contested, not confirmed.","label":"Zacks","url":"https://www.zacks.com/stock/news/2995803/3-software-etfs-to-buy-as-the-saaspocalypse-bottoms-out"},
  "If platform names like NOW/HUBS keep rolling over, the 'broad leadership' thesis narrows to a handful of winners."),
 ("theme","SMH","Semiconductors (theme)",{"tickers":SEMIS},
  "One of the clearest bear signals — deeply negative relative strength, Stage-4 heavy. Analog/legacy names are holding while the equipment makers and leaders sell.",
  {"text":"Chips plunged in December — the SOX fell 6.4% on Dec 5 after briefly topping 10,000, and SMH has been reported well off its peak.","label":"247WallSt","url":"https://247wallst.com/investing/2026/12/05/chip-stocks-plunge-as-the-sox-falls-6-4-a-day-after-topping-10000/"},
  "Record ETF inflows plus deeply oversold conditions make semis prone to violent relief rallies — and TXN/NXPI are already bucking the trend."),
 ("theme","XBI","Biotech (theme)",{"tickers":BIO},
  "A clean cohort — buys with no sells, all advancing. A narrower sample, but uniformly strong.",
  {"text":"Biotech ETFs rallied ~13% in two weeks heading into December's medical meetings, with an active M&A and clinical-data calendar.","label":"Webull / Finviz","url":"https://www.webull.com/news/16029952469853184"},
  "Small sample, and biotech is binary-event driven — one trial miss can reprice the whole group fast."),
 ("theme","KRE","Regional Banks (theme)",{"tickers":REGB},
  "The board's clearest single signal — no buys, all sells, every name in Stage 4 decline, with deeply negative relative strength.",
  {"text":"Regional banks hit their weakest level vs. the S&P 500 in KRE's 20-year history (Dec 26), extending a record losing streak.","label":"247WallSt, Dec 26","url":"https://247wallst.com/investing/2026/12/26/regional-bank-stocks-just-hit-their-weakest-point-vs-the-sp-500-in-kres-20-year-history/"},
  "Sentiment is washed out and historically stretched — crowded shorts plus any Fed easing is exactly the setup for a sharp counter-trend rally."),
]
STAGE_KEY = {'Stage 1':'s1','Stage 2':'s2','Stage 3':'s3','Stage 4':'s4'}

# How the scanner assigns a verdict (mirrors scan/daily_scan.py) — shown on the
# changes page so a BUY<->SELL move is explainable.
METHODOLOGY = {
    "buy": "BUY — buyScore \u2265 75 and the stock is in a Stage 2 (advancing) trend.",
    "sell": "SELL — sellScore \u2265 55 while in Stage 4 (declining), or buyScore below 55 with sellScore \u2265 45.",
    "watch": "WATCH — buyScore \u2265 55 but not a BUY (else NEUTRAL).",
    "components": "buyScore (0\u2013110) = trend / Stage-2 quality (40) + fundamentals (40) + risk/reward (15) + relative strength vs SPY (10) + volume (10). sellScore (0\u2013100) is a separate Stage-4 breakdown model.",
    "note": "A decision flips when these cross together: the trend stage turns (e.g. Stage 2\u21924), buyScore falls under 75, and the bearish sellScore rises \u2014 or the reverse for SELL\u2192BUY.",
}
COMP_LABELS = {"trend":"trend/stage","fundamentals":"fundamentals","volume":"volume",
               "relative_strength":"RS vs SPY","risk_reward":"risk/reward"}

def _num(x):
    return ("%g" % x) if isinstance(x, (int, float)) else "\u2014"

def _top_driver(cur_it, prev_it):
    """Largest-moving buyScore component between the two scans, if notable."""
    if not cur_it or not prev_it:
        return None
    cw = cur_it.get('weights') or {}; pw = prev_it.get('weights') or {}
    best = None
    for k in ("trend","fundamentals","volume","relative_strength","risk_reward"):
        if isinstance(cw.get(k), (int, float)) and isinstance(pw.get(k), (int, float)):
            d = abs(cw[k] - pw[k])
            if best is None or d > best[0]:
                best = (d, k, pw[k], cw[k])
    if not best or best[0] < 1:
        return None
    _, k, p, c = best
    return f"driver: {COMP_LABELS[k]} {_num(p)}\u2192{_num(c)}"

def why_change(cur_it, prev_it, kind):
    """One compact sentence explaining a verdict move against the scanner's rule."""
    cstage = (cur_it.get('stage','') if cur_it else '').split(' - ')[0]
    pstage = (prev_it.get('stage','') if prev_it else '').split(' - ')[0]
    cb = cur_it.get('buyScore') if cur_it else None
    cs = cur_it.get('sellScore') if cur_it else None
    pb = prev_it.get('buyScore') if prev_it else None
    ps = prev_it.get('sellScore') if prev_it else None
    stage_txt = f"{pstage}\u2192{cstage}" if (pstage and cstage and pstage != cstage) else (cstage or pstage)
    bits = []
    if kind == 'new_buy':
        bits.append(f"buyScore {_num(pb)}\u2192{_num(cb)} (BUY needs \u226575 in Stage 2)")
        if stage_txt: bits.append(stage_txt)
    elif kind == 'new_sell':
        if cstage == 'Stage 4' and isinstance(cs, (int, float)) and cs >= 55:
            bits.append(f"sellScore {_num(ps)}\u2192{_num(cs)} (\u226555 in Stage 4)")
        elif isinstance(cb, (int, float)) and cb < 55 and isinstance(cs, (int, float)) and cs >= 45:
            bits.append(f"buyScore fell to {_num(cb)} (<55), sellScore {_num(cs)} (\u226545)")
        else:
            bits.append(f"sellScore {_num(ps)}\u2192{_num(cs)}, buyScore {_num(pb)}\u2192{_num(cb)}")
        if stage_txt: bits.append(stage_txt)
    elif kind == 'dropped_buy':
        bits.append(f"buyScore {_num(pb)}\u2192{_num(cb)} (below 75)")
        if pstage != cstage and stage_txt: bits.append(stage_txt)
    elif kind == 'dropped_sell':
        bits.append(f"sellScore {_num(ps)}\u2192{_num(cs)}, buyScore {_num(pb)}\u2192{_num(cb)}")
        if pstage != cstage and stage_txt: bits.append(stage_txt)
    elif kind == 'flip':
        bits.append(f"buyScore {_num(pb)}\u2192{_num(cb)}, sellScore {_num(ps)}\u2192{_num(cs)}")
        if stage_txt: bits.append(stage_txt)
    drv = _top_driver(cur_it, prev_it)
    if drv: bits.append(drv)
    return " \u00b7 ".join(b for b in bits if b)

# ---- helpers ---------------------------------------------------------------
def load(path):
    d = json.load(open(path))
    items = {}
    for bucket in ('buys','watch','sells'):
        for it in d.get(bucket, []):
            it['_b'] = bucket
            items[it['ticker']] = it
    return d, items

def members(items, sel):
    if 'sector' in sel:
        return [i for i in items.values() if i.get('sector') == sel['sector']]
    return [i for i in items.values() if i['ticker'] in sel['tickers']]

def stance(buys, sells, rs):
    """Ratio-dominant: a near-even split reads Mixed regardless of RS."""
    if buys >= 2*sells or (buys > sells and rs >= 15):
        return "Constructive", "good"
    if sells >= 2*buys or (sells > buys and rs <= -15):
        return "Bearish", "bad"
    return "Mixed", "warn"

def etf_stats(group):
    c = collections.Counter(i['_b'] for i in group)
    stages = {}
    for i in group:
        k = STAGE_KEY.get(i.get('stage','').split(' - ')[0])
        if k:
            stages[k] = stages.get(k, 0) + 1
    rsv = [i.get('rs_vs_spy') for i in group if isinstance(i.get('rs_vs_spy'), (int, float))]
    rs = round(sum(rsv)/len(rsv), 1) if rsv else 0.0
    return c.get('buys',0), c.get('watch',0), c.get('sells',0), rs, stages

# ---- snapshot (board) ------------------------------------------------------
def build_board(d, items, catalysts):
    etfs = []
    for tier, sym, name, sel, thesis, default_cat, risk in NARR:
        g = members(items, sel)
        b, w, s, rs, stages = etf_stats(g)
        st_name, lean = stance(b, s, rs)
        n = len(g)
        s2, s4 = stages.get('s2', 0), stages.get('s4', 0)
        signals = [
            f"{b} buys vs {s} sells" if s else f"{b} buys, 0 sells",
            f"RS {rs:+.1f} vs SPY",
            f"{s2} of {n} Stage 2 advancing" + (f", {s4} Stage 4" if s4 else ""),
        ]
        cat = catalysts.get(sym, default_cat)
        cat_obj = None
        if cat:
            cat_obj = {"text": cat["text"], "src": {"label": cat["label"], "url": cat["url"]}}
        buys = sorted((i for i in g if i['_b']=='buys'), key=lambda x:-(x.get('buyScore') or 0))[:4]
        sells = sorted((i for i in g if i['_b']=='sells'), key=lambda x:-(x.get('sellScore') or 0))[:4]
        etfs.append({
            "tier": tier, "t": sym, "name": name, "stance": st_name, "lean": lean,
            "buys": b, "watch": w, "sells": s, "rs": rs, "stages": stages,
            "thesis": thesis, "signals": signals, "catalyst": cat_obj, "risk": risk,
            "up": [[i['ticker'], i.get('buyScore')] for i in buys],
            "dn": [[i['ticker'], i.get('sellScore')] for i in sells],
        })
    # breadth framing card
    allstage = collections.Counter(i.get('stage','').split(' - ')[0] for i in items.values())
    tot = sum(allstage.values()); s2a = allstage.get('Stage 2',0); s4a = allstage.get('Stage 4',0)
    mk = d['market']
    supportive = mk.get('regime_supportive')
    rsp_cat = catalysts.get("RSP", {
        "text":"The equal-weight S&P 500 (RSP) slipped below its 200-day average even as the cap-weighted index held — confirming leadership is narrow.",
        "label":"TheStreet Pro",
        "url":"https://pro.thestreet.com/market-commentary/mondays-charts-the-equal-weighted-sp-500-edges-below-its-200-dma-as-the-nasdaq-100-nears-a-death-cross"})
    etfs.append({
        "tier":"breadth","t":"RSP","name":"Breadth — Equal-weight vs SPY",
        "stance":"Mixed","lean":"warn","buys":None,"watch":None,"sells":None,"rs":None,"stages":None,
        "thesis": (f"A framing tile, not a holdings scan. SPY is advancing, but with only "
                   f"{mk['breadth_pct_stage2']}% of names Stage 2 and {s4a} of {tot} already "
                   f"Stage 4, the advance is being carried by a narrow group of leaders."),
        "signals":[f"Breadth: {mk['breadth_pct_stage2']}% of universe Stage 2",
                   f"{s2a} Stage 2 vs {s4a} Stage 4 (of {tot} scanned)",
                   "SPY regime " + ("supportive" if supportive else "not supportive") + ", but thin beneath it"],
        "catalyst":{"text":rsp_cat["text"],"src":{"label":rsp_cat["label"],"url":rsp_cat["url"]}},
        "risk":"Narrow advances can persist, but they're fragile — if the few leaders crack, there's little underneath to hold the index up.",
        "up":None,"dn":None})
    asof = d['generated_at'][:16].replace('T',' ') + " UTC (post-close scan)"
    dq = d.get('data_quality', {})
    degraded = bool(dq.get('degraded') or dq.get('rate_limited'))
    breadth = mk['breadth_pct_stage2']
    market = {
        "asof": asof,
        "read": ("SPY is " + mk['spy_stage'] + " and the regime reads "
                 + ("supportive" if supportive else "not supportive")
                 + f" — but only ~{round(breadth)}% of the scanned universe is Stage 2. "
                 "This is a narrow, mega-cap-led tape where leadership and laggards are sharply separated."),
        "tiles": [
            {"lbl":"SPY Stage","val":mk['spy_stage'].split(' - ')[0],"note":mk['spy_stage'].split(' - ')[-1],
             "tone":"good" if 'Stage 2' in mk['spy_stage'] else "warn"},
            {"lbl":"Regime","val":"Supportive" if supportive else "Caution",
             "note":"trend-following OK" if supportive else "defensive","tone":"good" if supportive else "warn"},
            {"lbl":"Breadth (Stage 2)","val":f"{breadth}%","note":"narrow / fragile" if breadth<40 else "healthy",
             "tone":"warn" if breadth<40 else "good"},
            {"lbl":"Scan coverage","val":f"{dq.get('coverage_pct','?')}%",
             "note":"partial · degraded" if degraded else "full scan · not degraded","tone":"warn" if degraded else "good"},
        ],
    }
    tmpl = (TEMPLATES / "board.html").read_text()
    html = tmpl.replace("__MARKET__", json.dumps(market)).replace("__ETFS__", json.dumps(etfs))
    return html

# ---- changes ---------------------------------------------------------------
def etf_stance_map(items):
    out = {}
    for tier, sym, name, sel, *_ in NARR:
        g = members(items, sel)
        b, w, s, rs, _ = etf_stats(g)
        st, _lean = stance(b, s, rs)
        out[sym] = {"name": name, "buys": b, "sells": s, "rs": rs, "stance": st}
    return out

def meta(items, t):
    i = items.get(t, {})
    return {"ticker": t, "name": i.get('name', t), "sector": i.get('sector','?'),
            "buyScore": i.get('buyScore'), "sellScore": i.get('sellScore'),
            "stage": i.get('stage','').split(' - ')[0]}

def build_changes(cur_d, cur, prev_d, prev):
    def tk(items, k): return {i['ticker'] for i in items.values() if i['_b']==k}
    cb, pb = tk(cur,'buys'), tk(prev,'buys')
    cs, ps = tk(cur,'sells'), tk(prev,'sells')
    cur_st, prev_st = etf_stance_map(cur), etf_stance_map(prev)
    etf = []
    for sym in cur_st:
        if sym in prev_st:
            etf.append({"sym": sym, "name": cur_st[sym]["name"],
                        "cur": {k:cur_st[sym][k] for k in ("buys","sells","rs","stance")},
                        "prev": {k:prev_st[sym][k] for k in ("buys","sells","rs","stance")},
                        "changed": cur_st[sym]["stance"] != prev_st[sym]["stance"]})
    cs_val = lambda m: -(m['sellScore'] or 0)
    cb_val = lambda m: -(m['buyScore'] or 0)

    def mover(scan_items, t, kind):
        m = meta(scan_items, t)
        m["why"] = why_change(cur.get(t), prev.get(t), kind)
        m["prev_verdict"] = (prev.get(t) or {}).get("verdict")
        return m

    def flip(t, frm, to):
        return {"ticker": t, "from": frm, "to": to,
                "why": why_change(cur.get(t), prev.get(t), "flip")}

    chg = {
        "cur_asof": cur_d['generated_at'], "prev_asof": prev_d['generated_at'],
        "method": METHODOLOGY,
        "new_buys": sorted((mover(cur,t,"new_buy") for t in cb-pb), key=cb_val),
        "dropped_buys": sorted((mover(prev,t,"dropped_buy") for t in pb-cb), key=cb_val),
        "new_sells": sorted((mover(cur,t,"new_sell") for t in cs-ps), key=cs_val),
        "dropped_sells": sorted((mover(prev,t,"dropped_sell") for t in ps-cs), key=cs_val),
        "flips": ([flip(t,"BUY","SELL") for t in (cs & pb)]
                  + [flip(t,"SELL","BUY") for t in (cb & ps)]),
        "etf": etf,
        "etf_changed": [e for e in etf if e["changed"]],
        "market": {"cur": cur_d['market'], "prev": prev_d['market']},
        "dq": cur_d.get('data_quality', {}),
    }
    tmpl = (TEMPLATES / "changes.html").read_text()
    html = tmpl.replace("__CHG__", json.dumps(chg))
    return html, chg

# ---- cli -------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Build ETF snapshot + changes HTML from scan JSONs.")
    ap.add_argument("--current", required=True, help="current scan-results.json")
    ap.add_argument("--previous", required=True, help="previous POST-CLOSE scan-results.json")
    ap.add_argument("--catalysts", help="optional JSON of per-ETF catalyst overrides")
    ap.add_argument("--out-dir", default="out", help="output directory")
    args = ap.parse_args()

    cur_d, cur = load(args.current)
    prev_d, prev = load(args.previous)
    catalysts = {}
    if args.catalysts:
        catalysts = json.load(open(args.catalysts))

    out = Path(args.out_dir); out.mkdir(parents=True, exist_ok=True)
    board_html = build_board(cur_d, cur, catalysts)
    changes_html, chg = build_changes(cur_d, cur, prev_d, prev)
    (out / "snapshot.html").write_text(board_html)
    (out / "changes.html").write_text(changes_html)

    n_chg = (len(chg["new_buys"]) + len(chg["dropped_buys"]) + len(chg["new_sells"])
             + len(chg["dropped_sells"]) + len(chg["etf_changed"]) + len(chg["flips"]))
    print(f"snapshot.html + changes.html written to {out}/")
    print(f"changes: {len(chg['new_buys'])} new buys, {len(chg['dropped_buys'])} dropped, "
          f"{len(chg['new_sells'])} new sells, {len(chg['dropped_sells'])} dropped, "
          f"{len(chg['etf_changed'])} ETF stance Δ ({n_chg} total)")

if __name__ == "__main__":
    main()
