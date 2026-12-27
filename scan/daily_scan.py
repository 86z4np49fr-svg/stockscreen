#!/usr/bin/env python3
"""
Daily weighted screening for StockScreen Pro.

Runs server-side on GitHub Actions (free, no browser rate limits, no CORS,
no Finnhub/Twelve Data quota). Fetches ~1 year of daily prices + fundamentals
per ticker from Yahoo Finance via yfinance and scores each with a weighted
weighted trend/fundamentals/risk model, then buckets results into
BUY / WATCH / SELL and writes data/scan-results.json for the web app.

Weighted BUY score (0-110):
  - Trend / Stage-2 quality ....... 40  (distance above SMAs + SMA slopes, linear)
  - Fundamentals .................. 40  (revenue growth, EPS growth, margins)
  - Risk / Reward ................. 15  (ATR-based stop vs 30% target)
  - Relative strength vs SPY ...... 10  (RS slope, linear)
  - Volume behavior ............... 10  (up-day vs down-day volume)

SELL score (0-100) is a separate bearish model for Stage-4 breakdowns.
Educational use only — not financial advice.
"""

import json
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

# ~450 liquid US names grouped by sector. Each ticker carries its sector so the
# app can group/filter Buy/Watch/Sell by sector. Server-side = no quota.
SECTOR_MAP = {
    "Technology": [
        "AAPL","MSFT","NVDA","AVGO","ORCL","ADBE","CRM","AMD","INTC","QCOM","TXN","CSCO","IBM","NOW","INTU",
        "AMAT","MU","LRCX","KLAC","SNPS","CDNS","ADI","MRVL","NXPI","MCHP","ON","PLTR","SNOW","NET","DDOG",
        "CRWD","ZS","PANW","FTNT","WDAY","TEAM","HUBS","MDB","ANET","SMCI","DELL","HPQ","HPE","WDC","STX",
        "GLW","KEYS","TEL","APH","CDW","GRMN","PATH","S","GTLB","ESTC","CFLT","FSLY","AKAM","CALX","PRGS","SPSC",
    ],
    "Communication Services": [
        "GOOGL","GOOG","META","NFLX","DIS","CMCSA","T","VZ","TMUS","CHTR","EA","TTWO","ROKU","SPOT","OMC",
        "IPG","WBD","PARA","FOXA","LYV","MTCH","PINS","SNAP","SHEN","CCOI","TDS","NYT",
    ],
    "Consumer Discretionary": [
        "AMZN","TSLA","HD","LOW","MCD","SBUX","NKE","LULU","TJX","ROST","DG","DLTR","CMG","YUM","DPZ","ORLY",
        "AZO","BKNG","MAR","HLT","RCL","CCL","NCLH","F","GM","APTV","DHI","LEN","NVR","PHM","WHR","UBER","LYFT",
        "ABNB","DASH","EBAY","ETSY","W","RH","BBY","ULTA","DKS","BBWI","BOOT","SCVL","HIBB","CVNA","DKNG","RBLX",
        "TOST","SHOP","SE","MELI","GLOB","AFRM","HOOD","U",
    ],
    "Consumer Staples": [
        "WMT","COST","PG","KO","PEP","CL","KMB","MDLZ","MO","PM","KHC","GIS","HSY","KDP","MNST","EL","TGT",
        "SYY","ADM","KR","STZ","TSN","HRL","K","CAG","CHD","CLX","MKC","SJM",
    ],
    "Healthcare": [
        "LLY","UNH","JNJ","ABBV","MRK","TMO","ABT","DHR","PFE","AMGN","ISRG","SYK","BSX","MDT","GILD","VRTX",
        "REGN","CI","CVS","HUM","ELV","ZTS","BDX","HCA","MCK","CNC","MRNA","BIIB","IQV","IDXX","DXCM","A",
        "EW","RMD","WST","ALGN","MTD","STE","COO","BAX","ZBH","HOLX","PODD","OMI","ICUI","SUPN","CAH","COR",
    ],
    "Financials": [
        "JPM","BAC","WFC","C","GS","MS","SCHW","BLK","SPGI","AXP","V","MA","PYPL","COF","USB","PNC","TFC",
        "CB","MMC","AON","ICE","CME","MCO","PGR","TRV","AIG","MET","PRU","ALL","AFL","BK","STT","FITB","HBAN",
        "RF","CFG","KEY","MTB","NTRS","DFS","SYF","FIS","FISV","GPN","HOMB","WAFD","PFS","SOFI","COIN",
    ],
    "Industrials": [
        "CAT","DE","HON","GE","BA","LMT","RTX","NOC","GD","UNP","UPS","FDX","CSX","NSC","EMR","ETN","ITW",
        "PH","ROK","CMI","PCAR","GWW","FAST","PAYX","ADP","WM","RSG","MMM","LHX","TDG","CARR","OTIS","JCI",
        "AME","ROP","DOV","IR","XYL","FTV","URI","PWR","WERN","MLI","AAON",
    ],
    "Energy": [
        "XOM","CVX","COP","SLB","EOG","MPC","PSX","VLO","OXY","WMB","KMI","OKE","HES","DVN","FANG","HAL","BKR",
        "CTRA","MRO","APA","EQT","TRGP","LNG","SM","CRGY","REPX",
    ],
    "Materials": [
        "LIN","APD","SHW","ECL","NEM","FCX","NUE","STLD","VMC","MLM","DOW","DD","PPG","IFF","ALB","CE","CF",
        "MOS","FMC","SXT","KWR","ASH",
    ],
    "Utilities": [
        "NEE","DUK","SO","D","AEP","EXC","SRE","XEL","ED","PEG","AEE","WEC","ES","PCG","DTE","PPL","FE","EIX",
        "CMS","CNP","ATO","LNT","NI","AVA","OGS","NWN",
    ],
    "Real Estate": [
        "AMT","PLD","EQIX","CCI","PSA","O","SPG","WELL","DLR","SBAC","VICI","AVB","EQR","EXR","INVH","MAA",
        "ESS","KIM","UDR","CPT","IRT","UMH","SBRA",
    ],
}

# Flat {ticker: sector} lookup and the universe list.
TICKER_SECTOR = {}
for _sec, _tickers in SECTOR_MAP.items():
    for _t in _tickers:
        TICKER_SECTOR.setdefault(_t, _sec)   # first assignment wins (no dup sectors)
UNIVERSE = sorted(TICKER_SECTOR.keys())

BENCHMARK = "SPY"


# ---------- indicators ----------
def sma(series, period):
    if len(series) < period:
        return np.nan
    return series.iloc[-period:].mean()


def sma_series(series, period):
    return series.rolling(window=period, min_periods=period).mean()


def slope_pct_per_day(series, periods=20):
    """Linear-regression slope over recent periods, as % of avg price per day."""
    s = series.dropna()
    if len(s) < periods:
        return 0.0
    recent = s.iloc[-periods:]
    x = np.arange(len(recent))
    if np.std(x) == 0:
        return 0.0
    coef = np.polyfit(x, recent.values, 1)[0]
    avg = np.mean(recent.values)
    return (coef / avg * 100) if avg else 0.0


def atr(df, period=14):
    high, low, close = df["High"], df["Low"], df["Close"]
    prev_close = close.shift(1)
    tr = pd.concat([(high - low), (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    return tr.rolling(period).mean().iloc[-1]


def classify_stage(closes):
    price = closes.iloc[-1]
    s50, s150, s200 = sma(closes, 50), sma(closes, 150), sma(closes, 200)
    s200_prev = closes.iloc[-222:-22].mean() if len(closes) >= 222 else np.nan
    if np.isnan(s50) or np.isnan(s200):
        return "Unknown"
    rising200 = (not np.isnan(s200_prev)) and s200 > s200_prev
    aligned = (not np.isnan(s150)) and s50 > s150 > s200
    if price < s50 and price < s200 and s50 < s200:
        return "Stage 4 - Declining"
    if price > s50 and s50 > s200 and rising200:
        return "Stage 2 - Advancing"
    if price > s200 and not aligned:
        return "Stage 1 - Basing"
    return "Stage 3 - Topping"


# ---------- weighted BUY score (0-110) ----------
def score_trend(closes, price):
    """Stage-2 quality: 40 pts max."""
    s50, s200 = sma(closes, 50), sma(closes, 200)
    if np.isnan(s50) or np.isnan(s200):
        return 0.0, {}
    dist50 = (price - s50) / s50 * 100
    dist200 = (price - s200) / s200 * 100
    slope50 = slope_pct_per_day(sma_series(closes, 50), 20)
    slope200 = slope_pct_per_day(sma_series(closes, 200), 20)
    distance = min(15, max(0, (dist50 / 15.0 * 10) + (dist200 / 20.0 * 5)))
    slope = min(15, max(0, (slope50 / 0.08 * 10) + (slope200 / 0.05 * 5)))
    trend = distance + slope
    # over-extension penalty
    if dist50 > 30:
        trend -= 10
    elif dist50 > 20:
        trend -= 5
    trend = max(0, min(trend, 40))
    return trend, {"dist50": round(dist50, 1), "slope50": round(slope50, 3)}


def score_fundamentals(info):
    """Revenue growth + EPS growth + margins: 40 pts max. Neutral if missing.
    Returns (score, have_count) where have_count is how many of the 3
    components were backed by REAL data (0-3). 0 => fully neutral placeholder.
    """
    if not info:
        return 20.0, 0
    score = 0.0
    have = 0
    # Revenue growth (15 pts): map 0->0, +20% YoY -> 15
    rev = info.get("revenueGrowth")
    if rev is not None:
        score += min(15, max(0, (rev * 100) / 20.0 * 15)); have += 1
    else:
        score += 7.5
    # EPS growth (15 pts): map -20%->0, +60%->15 (linear (eps+20)/80*15)
    eps = info.get("earningsGrowth")
    if eps is not None:
        score += min(15, max(0, ((eps * 100) + 20) / 80.0 * 15)); have += 1
    else:
        score += 7.5
    # Profit margin (10 pts): 0->0, 20%+->10
    margin = info.get("profitMargins")
    if margin is not None:
        score += min(10, max(0, (margin * 100) / 20.0 * 10)); have += 1
    else:
        score += 5
    return min(40, score), have


def score_volume(df):
    """Up-day vs down-day volume: 10 pts, neutral 5."""
    if "Volume" not in df.columns or len(df) < 30:
        return 5.0
    closes = df["Close"].iloc[-6:]
    vols = df["Volume"].iloc[-5:]
    up_v = dn_v = up_n = dn_n = 0.0
    for i in range(1, len(closes)):
        chg = closes.iloc[i] - closes.iloc[i - 1]
        v = vols.iloc[i - 1]
        if chg > 0:
            up_v += v; up_n += 1
        else:
            dn_v += v; dn_n += 1
    avg_up = up_v / up_n if up_n else 0
    avg_dn = dn_v / dn_n if dn_n else 0
    ratio = (avg_up / avg_dn) if avg_dn > 0 else 1.0
    return min(10, max(0, 5 + (ratio - 1.0) * 10))


def score_rs(closes, spy_closes):
    """RS-slope vs SPY: 10 pts, neutral 5."""
    n = min(len(closes), len(spy_closes))
    if n < 40:
        return 5.0, None
    rs = (closes.iloc[-n:].values / spy_closes.iloc[-n:].values)
    rs = pd.Series(rs)
    rs_slope = slope_pct_per_day(rs, 20) / 100.0  # back to raw ratio slope scale
    # Linear RS-slope mapping: 5 + rs_slope*scale, on a ~-0.3..0.3 slope scale
    sc = min(10, max(0, 5 + (rs_slope * 1667)))  # scale factor to match pct slope
    # 6-month relative return for display
    lb = 126
    diff = None
    if len(closes) > lb and len(spy_closes) > lb:
        sret = (closes.iloc[-1] - closes.iloc[-1 - lb]) / closes.iloc[-1 - lb]
        mret = (spy_closes.iloc[-1] - spy_closes.iloc[-1 - lb]) / spy_closes.iloc[-1 - lb]
        diff = round((sret - mret) * 100, 1)
    return sc, diff


def score_risk_reward(df, closes, price, stage):
    """ATR-stop vs 30% target: 15 pts."""
    a = atr(df, 14)
    if a is None or np.isnan(a) or a <= 0:
        return 0.0, None
    stop = price - 2.0 * a
    risk = price - stop
    target = price * 1.30 if stage.startswith("Stage 2") else (sma(closes, 50) * 1.25 if not np.isnan(sma(closes, 50)) else price * 1.25)
    reward = target - price
    if risk <= 0:
        return 0.0, None
    rr = reward / risk
    sc = 0.0 if rr < 2.0 else min(15, (rr - 2.0) * 6 + 3)
    return sc, round(rr, 2)


# ---------- bearish SELL score (0-100) ----------
def score_sell(closes, df, spy_closes, price):
    s50, s150, s200 = sma(closes, 50), sma(closes, 150), sma(closes, 200)
    if np.isnan(s50) or np.isnan(s200):
        return 0.0
    score = 0.0
    # below key SMAs (40)
    if price < s50: score += 12
    if price < s200: score += 16
    if (not np.isnan(s150)) and s50 < s150: score += 6
    if s50 < s200: score += 6
    # falling SMAs (25)
    slope50 = slope_pct_per_day(sma_series(closes, 50), 20)
    slope200 = slope_pct_per_day(sma_series(closes, 200), 20)
    if slope50 < 0: score += min(15, abs(slope50) / 0.08 * 15)
    if slope200 < 0: score += min(10, abs(slope200) / 0.05 * 10)
    # distance below 52w high / near 52w low (20)
    hi = df["High"].iloc[-252:].max() if len(df) >= 252 else df["High"].max()
    lo = df["Low"].iloc[-252:].min() if len(df) >= 252 else df["Low"].min()
    below_high = (hi - price) / hi * 100
    score += min(12, below_high / 50.0 * 12)   # 50%+ off highs -> full
    near_low = (price - lo) / lo * 100
    score += min(8, max(0, (20 - near_low) / 20.0 * 8))  # within 20% of lows
    # negative RS (15)
    _, diff = score_rs(closes, spy_closes)
    if diff is not None and diff < 0:
        score += min(15, abs(diff) / 30.0 * 15)
    return round(min(100, score), 1)


def analyze(ticker, df, spy_closes, info):
    closes = df["Close"].dropna()
    if len(closes) < 200:
        return None
    price = float(closes.iloc[-1])
    stage = classify_stage(closes)

    trend, tdet = score_trend(closes, price)
    fund, fund_have = score_fundamentals(info)
    vol = score_volume(df)
    rs, rs_diff = score_rs(closes, spy_closes)
    rr, rr_ratio = score_risk_reward(df, closes, price, stage)
    buy = round(trend + fund + vol + rs + rr, 1)

    sell = score_sell(closes, df, spy_closes, price)

    # verdict from weighted buy score + stage
    if buy >= 75 and stage.startswith("Stage 2"):
        verdict = "BUY"
    elif sell >= 55 and stage.startswith("Stage 4"):
        verdict = "SELL"
    elif buy >= 55:
        verdict = "WATCH"
    elif sell >= 45:
        verdict = "SELL"
    else:
        verdict = "WATCH" if buy >= 45 else "NEUTRAL"

    return {
        "ticker": ticker,
        "name": (info.get("name") if info else None) or ticker,
        "sector": TICKER_SECTOR.get(ticker, "Other"),
        "price": round(price, 2),
        "stage": stage,
        "buyScore": round(float(buy), 1),
        "sellScore": round(float(sell), 1),
        "verdict": verdict,
        "fundReal": fund_have > 0,
        "fundPartial": fund_have < 3,
        "rs_vs_spy": (round(float(rs_diff), 1) if rs_diff is not None else None),
        "rr_ratio": (round(float(rr_ratio), 2) if rr_ratio is not None else None),
        "weights": {
            "trend": round(float(trend), 1),
            "fundamentals": round(float(fund), 1),
            "volume": round(float(vol), 1),
            "relative_strength": round(float(rs), 1),
            "risk_reward": round(float(rr), 1),
        },
    }


# Tracks how often Yahoo rate-limited us this run.
RATE_LIMIT = {"hits": 0, "history_fails": 0, "info_fails": 0}


def _is_rate_limit(err):
    s = str(err).lower()
    return ("too many requests" in s or "rate limit" in s or "429" in s
            or "yfratelimit" in s or "expecting value" in s)  # JSON-decode failures are Yahoo throttling


def _retry(fn, label, tries=3, base_delay=2.0):
    """Call fn() with exponential backoff; flag rate limits. Returns fn() or None."""
    import time
    for attempt in range(1, tries + 1):
        try:
            return fn()
        except Exception as e:
            rl = _is_rate_limit(e)
            if rl:
                RATE_LIMIT["hits"] += 1
            if attempt < tries:
                delay = base_delay * (2 ** (attempt - 1)) + (0.3 * attempt)
                if rl:
                    print(f"  ⏳ {label}: rate limited (attempt {attempt}/{tries}), backing off {delay:.1f}s", file=sys.stderr)
                time.sleep(delay)
            else:
                flag = "RATE LIMIT" if rl else "failed"
                print(f"  ! {label}: {flag} after {tries} tries ({e})", file=sys.stderr)
    return None


def fetch_history(ticker):
    def _go():
        df = yf.Ticker(ticker).history(period="1y", interval="1d", auto_adjust=True)
        if df is None or df.empty or len(df) < 200:
            return None
        return df
    df = _retry(_go, f"{ticker} history")
    if df is None:
        RATE_LIMIT["history_fails"] += 1
    return df


def fetch_info(ticker):
    def _go():
        info = yf.Ticker(ticker).info
        return {
            "name": info.get("longName") or info.get("shortName"),
            "revenueGrowth": info.get("revenueGrowth"),
            "earningsGrowth": info.get("earningsGrowth"),
            "profitMargins": info.get("profitMargins"),
        }
    info = _retry(_go, f"{ticker} info", tries=2)
    if info is None:
        RATE_LIMIT["info_fails"] += 1
    return info


def main():
    print(f"Weighted daily scan starting — {len(UNIVERSE)} tickers")
    spy_df = fetch_history(BENCHMARK)
    if spy_df is None:
        print("FATAL: could not fetch SPY benchmark", file=sys.stderr)
        sys.exit(1)
    spy_closes = spy_df["Close"].dropna()

    import time
    results = []
    for i, t in enumerate(UNIVERSE, 1):
        df = fetch_history(t)
        if df is None:
            continue
        info = fetch_info(t)
        r = analyze(t, df, spy_closes, info)
        if r is None:
            continue
        results.append(r)
        if i % 25 == 0:
            print(f"  …{i}/{len(UNIVERSE)} scanned (rate-limit hits so far: {RATE_LIMIT['hits']})")
        time.sleep(0.4)  # polite pacing to avoid tripping Yahoo's limiter

    buys = sorted([r for r in results if r["verdict"] == "BUY"], key=lambda x: x["buyScore"], reverse=True)[:50]
    sells = sorted([r for r in results if r["verdict"] == "SELL"], key=lambda x: x["sellScore"], reverse=True)[:50]
    # Watch = everything else, ranked by how close to a buy it is
    watch = sorted([r for r in results if r["verdict"] in ("WATCH", "NEUTRAL")], key=lambda x: x["buyScore"], reverse=True)[:50]

    spy_stage = classify_stage(spy_closes)
    market_ok = spy_stage.startswith("Stage 1") or spy_stage.startswith("Stage 2")
    stage2 = sum(1 for r in results if r["stage"].startswith("Stage 2"))
    breadth = round(stage2 / len(results) * 100, 1) if results else 0.0

    # Per-sector summary: avg buy score + top buy/sell within each sector.
    sectors = {}
    for r in results:
        sec = r.get("sector", "Other")
        sectors.setdefault(sec, []).append(r)
    sector_summary = []
    for sec, rs in sectors.items():
        avg_buy = round(sum(x["buyScore"] for x in rs) / len(rs), 1)
        n_buy = sum(1 for x in rs if x["verdict"] == "BUY")
        n_sell = sum(1 for x in rs if x["verdict"] == "SELL")
        top = sorted(rs, key=lambda x: x["buyScore"], reverse=True)[0]
        sector_summary.append({
            "sector": sec, "count": len(rs), "avg_buy": avg_buy,
            "buys": n_buy, "sells": n_sell,
            "top_ticker": top["ticker"], "top_score": top["buyScore"],
        })
    sector_summary.sort(key=lambda x: x["avg_buy"], reverse=True)

    total = len(UNIVERSE)
    coverage = round(len(results) / total * 100, 1) if total else 0.0
    # A run is "degraded" if we lost a meaningful share of the universe to throttling.
    rate_limited = RATE_LIMIT["hits"] > 0
    degraded = coverage < 85.0 or RATE_LIMIT["hits"] >= 20
    data_quality = {
        "rate_limited": bool(rate_limited),
        "rate_limit_hits": RATE_LIMIT["hits"],
        "history_failures": RATE_LIMIT["history_fails"],
        "info_failures": RATE_LIMIT["info_fails"],
        "coverage_pct": coverage,
        "degraded": bool(degraded),
        "note": ("Yahoo rate-limited this run; some names may be missing or have neutral fundamentals."
                 if (rate_limited or degraded) else "Full run, no rate limiting detected."),
    }

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "universe_size": len(UNIVERSE),
        "scanned": len(results),
        "data_quality": data_quality,
        "market": {
            "spy_stage": spy_stage,
            "breadth_pct_stage2": breadth,
            "regime_supportive": bool(market_ok),
        },
        "scoring": {
            "model": "Weighted trend/fundamentals/risk",
            "buy_max": 110,
            "components": {"trend": 40, "fundamentals": 40, "risk_reward": 15, "relative_strength": 10, "volume": 10},
        },
        "sectors": sector_summary,
        "buys": buys,
        "watch": watch,
        "sells": sells,
        "counts": {"buy": len(buys), "watch": len(watch), "sell": len(sells), "scanned": len(results)},
    }

    os.makedirs("data", exist_ok=True)
    with open("data/scan-results.json", "w") as f:
        json.dump(out, f, indent=2)
    print(f"\nWrote data/scan-results.json — {len(results)}/{total} scanned ({coverage}% coverage), "
          f"{len(buys)} buys / {len(watch)} watch / {len(sells)} sells, "
          f"SPY {spy_stage}, breadth {breadth}%")
    if rate_limited or degraded:
        print(f"⚠ YAHOO RATE LIMIT FLAGGED: {RATE_LIMIT['hits']} hits, "
              f"{RATE_LIMIT['history_fails']} history fails, {RATE_LIMIT['info_fails']} info fails. "
              f"Run marked degraded={degraded}.", file=sys.stderr)


if __name__ == "__main__":
    main()
