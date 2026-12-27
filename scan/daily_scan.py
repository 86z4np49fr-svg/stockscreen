#!/usr/bin/env python3
"""
Daily Minervini Trend Template scan for StockScreen Pro.

Runs server-side on GitHub Actions (free, no browser rate limits, no CORS,
no Finnhub/Twelve Data quota). Fetches ~1 year of daily prices per ticker
from Yahoo Finance via yfinance, scores each against the 8-point Minervini
Trend Template (phase classification + relative strength vs SPY), and writes
data/scan-results.json for the web app (index.html) to read and display.

Methodology adapted from RyanJHamby/stock-screener (MIT licensed).
Educational use only — not financial advice.
"""

import json
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yfinance as yf

# Curated liquid universe. Extend freely — GitHub Actions has no quota wall.
UNIVERSE = [
    "NVDA", "MSFT", "AAPL", "META", "AVGO", "AMZN", "GOOGL", "LLY", "JPM", "XOM",
    "COST", "WMT", "V", "UNH", "HD", "PG", "MA", "ORCL", "CVX", "MRK",
    "ABBV", "KO", "PEP", "BAC", "CRM", "AMD", "NFLX", "ADBE", "TMO", "ACN",
    "LIN", "MCD", "ABT", "CSCO", "WFC", "DHR", "INTU", "QCOM", "TXN", "PM",
    "IBM", "GE", "CAT", "NOW", "ISRG", "AMGN", "SPGI", "UBER", "BKNG", "PLTR",
]

BENCHMARK = "SPY"


def sma(series, period):
    if len(series) < period:
        return np.nan
    return series.iloc[-period:].mean()


def sma_at(series, period, offset):
    """SMA ending `offset` bars before the last bar."""
    end = len(series) - offset
    if end < period:
        return np.nan
    return series.iloc[end - period:end].mean()


def rel_strength(stock_closes, spy_closes, lb=126):
    if len(stock_closes) < lb + 1 or len(spy_closes) < lb + 1:
        return None
    s = (stock_closes.iloc[-1] - stock_closes.iloc[-1 - lb]) / stock_closes.iloc[-1 - lb]
    m = (spy_closes.iloc[-1] - spy_closes.iloc[-1 - lb]) / spy_closes.iloc[-1 - lb]
    return {"stockRet": s * 100, "mktRet": m * 100, "diff": (s - m) * 100}


def classify_stage(closes):
    price = closes.iloc[-1]
    s50, s150, s200 = sma(closes, 50), sma(closes, 150), sma(closes, 200)
    s200prev = sma_at(closes, 200, 22)
    if np.isnan(s50) or np.isnan(s150) or np.isnan(s200):
        return "Unknown"
    rising200 = (not np.isnan(s200prev)) and s200 > s200prev
    aligned = s50 > s150 > s200
    below_all = price < s50 and price < s150 and price < s200
    if aligned and price > s50 and rising200:
        return "Stage 2 - Advancing"
    if price > s200 and not aligned:
        return "Stage 1 - Basing"
    if below_all and (not np.isnan(s200prev)) and s200 < s200prev:
        return "Stage 4 - Declining"
    return "Stage 3 - Topping"


def trend_template(df, spy_closes):
    closes = df["Close"].dropna()
    highs = df["High"].dropna()
    lows = df["Low"].dropna()
    if len(closes) < 200:
        return None
    price = closes.iloc[-1]
    s50, s150, s200 = sma(closes, 50), sma(closes, 150), sma(closes, 200)
    s200prev = sma_at(closes, 200, 22)
    hi52 = highs.iloc[-252:].max() if len(highs) >= 252 else highs.max()
    lo52 = lows.iloc[-252:].min() if len(lows) >= 252 else lows.min()
    rs = rel_strength(closes, spy_closes)

    criteria = []
    criteria.append(("Price above 150 & 200-day SMA", bool(price > s150 and price > s200), 15))
    criteria.append(("150-day SMA above 200-day SMA", bool(s150 > s200), 15))
    criteria.append(("200-day SMA trending up", bool((not np.isnan(s200prev)) and s200 > s200prev), 15))
    criteria.append(("50-day SMA above 150 & 200", bool(s50 > s150 and s50 > s200), 15))
    criteria.append(("Price above 50-day SMA", bool(price > s50), 10))
    pct_above_low = (price - lo52) / lo52 * 100
    criteria.append(("At least 30% above 52-week low", bool(pct_above_low >= 30), 15))
    pct_below_high = (hi52 - price) / hi52 * 100
    criteria.append(("Within 25% of 52-week high", bool(pct_below_high <= 25), 15))
    rs_pass = rs is not None and rs["diff"] > 0
    criteria.append(("Positive relative strength vs SPY", bool(rs_pass), 10))

    score = sum(pts for _, ok, pts in criteria if ok)
    pass_count = sum(1 for _, ok, _ in criteria if ok)
    stage = classify_stage(closes)
    strong = score >= 70 and pass_count >= 7
    verdict = "BUY CANDIDATE" if strong else ("WATCH" if score >= 55 else "AVOID")

    return {
        "price": round(float(price), 2),
        "score": int(score),
        "maxScore": 110,
        "passCount": int(pass_count),
        "stage": stage,
        "verdict": verdict,
        "pct_above_52w_low": round(float(pct_above_low), 1),
        "pct_below_52w_high": round(float(pct_below_high), 1),
        "rs_vs_spy": round(float(rs["diff"]), 1) if rs else None,
        "criteria": [{"label": l, "pass": ok, "pts": pts} for l, ok, pts in criteria],
    }


def fetch_history(ticker):
    try:
        df = yf.Ticker(ticker).history(period="1y", interval="1d", auto_adjust=True)
        if df is None or df.empty or len(df) < 200:
            return None
        return df
    except Exception as e:
        print(f"  ! {ticker}: fetch failed ({e})", file=sys.stderr)
        return None


def main():
    print(f"Minervini daily scan starting — {len(UNIVERSE)} tickers")
    spy_df = fetch_history(BENCHMARK)
    if spy_df is None:
        print("FATAL: could not fetch SPY benchmark", file=sys.stderr)
        sys.exit(1)
    spy_closes = spy_df["Close"].dropna()

    results = []
    for i, t in enumerate(UNIVERSE, 1):
        df = fetch_history(t)
        if df is None:
            print(f"  [{i}/{len(UNIVERSE)}] {t}: skipped (no data)")
            continue
        r = trend_template(df, spy_closes)
        if r is None:
            print(f"  [{i}/{len(UNIVERSE)}] {t}: skipped (insufficient history)")
            continue
        r["ticker"] = t
        results.append(r)
        print(f"  [{i}/{len(UNIVERSE)}] {t}: {r['score']}/110  {r['stage']}  {r['verdict']}")

    results.sort(key=lambda x: x["score"], reverse=True)

    # Market regime gate: how broad is participation? (share of names in Stage 2)
    stage2 = sum(1 for r in results if r["stage"].startswith("Stage 2"))
    breadth = round(stage2 / len(results) * 100, 1) if results else 0.0
    spy_stage = classify_stage(spy_closes)
    market_ok = spy_stage.startswith("Stage 1") or spy_stage.startswith("Stage 2")

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "universe_size": len(UNIVERSE),
        "scanned": len(results),
        "market": {
            "spy_stage": spy_stage,
            "breadth_pct_stage2": breadth,
            "regime_supportive": bool(market_ok),
        },
        "results": results,
    }

    import os
    os.makedirs("data", exist_ok=True)
    with open("data/scan-results.json", "w") as f:
        json.dump(out, f, indent=2)
    print(f"\nWrote data/scan-results.json — {len(results)} stocks, "
          f"SPY {spy_stage}, breadth {breadth}% Stage 2")


if __name__ == "__main__":
    main()
