"""Stage 2: Iron Condor backtest, Runs 0, 1 and 3.

Rules: iron-condor-backtest-spec.md (sections 5 to 11). Reads only the data that
download_data.py cached. No network needed.

  Run 0: video baseline, gross (no slippage, no costs)
  Run 1: video baseline, net (slippage + statutory costs)
  Run 3: Run 1 plus skip when daily Nifty 50 ADX(14) > 25 at the entry-day close
  (Run 2 was dropped.)

Outputs go to ./results: trades_run0.csv, trades_run1.csv, trades_run3.csv,
summary.txt, summary.json.

Run:  python backtest.py
"""

import json
import math
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).parent
DATA = BASE / "data"
CACHE = DATA / "fno_cache"
OUT = BASE / "results"
OUT.mkdir(exist_ok=True)

UNITS = 75
WING = 200
SLIPPAGE = 0.50          # rupees per unit per entry leg, against us (Runs 1 and 3)
MIN_PRICE = 0.05         # one tick; a slipped sell fill is not allowed below this
ADX_LIMIT = 25.0
ELM_CHANGE = date(2024, 11, 20)
VIDEO_UPLOAD = date(2023, 1, 18)
BROKERAGE = 20.0
GST = 0.18
SEBI_RATE = 10 / 1e7     # 10 rupees per crore
STAMP_RATE = 0.00003     # 0.003%, buy side

# (effective from, rate). Later rows override earlier ones.
STT_SELL = [(date.min, 0.0005), (date(2023, 4, 1), 0.000625),
            (date(2024, 10, 1), 0.001), (date(2026, 4, 1), 0.0015)]
STT_EXERCISE = [(date.min, 0.00125), (date(2026, 4, 1), 0.0015)]
NSE_TXN = [(date.min, 0.00053), (date(2023, 4, 1), 0.000495),
           (date(2024, 10, 1), 0.0003503), (date(2025, 1, 1), 0.0003553)]


def rate_on(d, schedule):
    r = None
    for start, rate in schedule:
        if d >= start:
            r = rate
    return r


def pdate(s):
    return datetime.strptime(s, "%d-%b-%Y").date()


def money(x):
    return f"{x:,.0f}"


# ---------------------------------------------------------------- data
nifty = pd.read_csv(DATA / "nifty50_daily.csv", parse_dates=["date"]).set_index("date")
nifty_close = {d.date(): v for d, v in nifty["close"].items()}
trading_days_sorted = sorted(nifty_close)


def settle_day(expiry):
    """Day the contract actually settles: the labelled expiry, or the previous
    trading day when the label falls on an exchange holiday (e.g. 2023-06-29)."""
    return max(d for d in trading_days_sorted if d <= expiry)


def compute_adx(df, n=14):
    h, l, c = df["high"], df["low"], df["close"]
    up, dn = h.diff(), -l.diff()
    plus_dm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    a = 1.0 / n
    atr = tr.ewm(alpha=a, adjust=False).mean()
    pdi = 100 * plus_dm.ewm(alpha=a, adjust=False).mean() / atr
    mdi = 100 * minus_dm.ewm(alpha=a, adjust=False).mean() / atr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi)
    return dx.ewm(alpha=a, adjust=False).mean()


adx = compute_adx(nifty)
adx_by_date = {d.date(): v for d, v in adx.items()}

entries = pd.read_csv(DATA / "entries.csv", parse_dates=["entry_date", "expiry"])


def load_leg(entry, expiry, opt, strike):
    path = CACHE / f"{entry}_{expiry}_{expiry}_{opt}_{int(strike)}.json"
    return json.loads(path.read_text())


# ---------------------------------------------------------------- one trade
def build_trade(e):
    entry, expiry = e["entry_date"].date(), e["expiry"].date()
    legs = {
        "short_ce": ("ce", e["short_ce"], "sell"),
        "long_ce": ("ce", e["long_ce"], "buy"),
        "short_pe": ("pe", e["short_pe"], "sell"),
        "long_pe": ("pe", e["long_pe"], "buy"),
    }
    t = {"entry_date": entry, "expiry": expiry, "dte_cal": int(e["dte_cal"]),
         "spot": float(e["spot"]), "vix": float(e["vix"]), "adx": adx_by_date.get(entry)}
    problems = []
    expiry_day_diffs = []
    settle = settle_day(expiry)
    S_exp = nifty_close[settle]
    t["settle_day"] = settle
    for name, (opt, strike, side) in legs.items():
        rows = load_leg(entry, expiry, opt, strike)
        entry_row = next((r for r in rows if pdate(r["FH_TIMESTAMP"]) == entry), None)
        t[f"{name}_strike"] = int(strike)
        if entry_row is None:
            problems.append(f"{name}: no row on entry day")
            t[f"{name}_close"], t[f"{name}_qty"] = None, 0.0
        else:
            t[f"{name}_close"] = float(entry_row["FH_CLOSING_PRICE"])
            t[f"{name}_qty"] = float(entry_row["FH_TOT_TRADED_QTY"])
            if t[f"{name}_qty"] <= 0:
                problems.append(f"{name}: zero volume on entry day")
        # diagnostic: expiry-day close vs intrinsic
        exp_row = next((r for r in rows if pdate(r["FH_TIMESTAMP"]) == settle), None)
        if exp_row is not None and S_exp is not None:
            intr = max(0.0, S_exp - strike) if opt == "ce" else max(0.0, strike - S_exp)
            if intr > 0:
                expiry_day_diffs.append(abs(float(exp_row["FH_CLOSING_PRICE"]) - intr))
    t["problems"] = "; ".join(problems)
    t["eligible"] = not problems
    t["expiry_close_vs_intrinsic"] = expiry_day_diffs
    t["S_expiry"] = S_exp
    return t


def price_trade(t, slip, with_costs):
    """Fills, settlement, P&L, margin and costs for one eligible trade."""
    sides = {"short_ce": "sell", "long_ce": "buy", "short_pe": "sell", "long_pe": "buy"}
    fills = {}
    for name, side in sides.items():
        c = t[f"{name}_close"]
        fills[name] = max(c - slip, MIN_PRICE) if side == "sell" else c + slip
    S = t["S_expiry"]
    k = {n: t[f"{n}_strike"] for n in sides}
    intr = {
        "short_ce": max(0.0, S - k["short_ce"]), "long_ce": max(0.0, S - k["long_ce"]),
        "short_pe": max(0.0, k["short_pe"] - S), "long_pe": max(0.0, k["long_pe"] - S),
    }
    pnl_unit = ((fills["short_ce"] - intr["short_ce"]) + (fills["short_pe"] - intr["short_pe"])
                + (intr["long_ce"] - fills["long_ce"]) + (intr["long_pe"] - fills["long_pe"]))
    gross = pnl_unit * UNITS

    credit_close = (t["short_ce_close"] + t["short_pe_close"]
                    - t["long_ce_close"] - t["long_pe_close"])
    elm = 0.08 if t["expiry"] >= ELM_CHANGE else 0.04
    margin_unit = (WING - credit_close) + elm * t["spot"]
    margin = margin_unit * UNITS

    out = {"fills": fills, "intrinsic": intr, "credit_close": credit_close,
           "credit_fill": (fills["short_ce"] + fills["short_pe"]
                           - fills["long_ce"] - fills["long_pe"]),
           "gross_pnl": gross, "margin_unit": margin_unit, "margin": margin}

    costs = {k_: 0.0 for k_ in ("brokerage", "stt_sell", "stt_exercise", "nse_txn",
                                "sebi", "stamp", "gst")}
    if with_costs:
        entry, expiry = t["entry_date"], t["expiry"]
        turnover = sum(fills[n] for n in sides) * UNITS
        sell_prem = (fills["short_ce"] + fills["short_pe"]) * UNITS
        buy_prem = (fills["long_ce"] + fills["long_pe"]) * UNITS
        costs["brokerage"] = BROKERAGE * 8          # 4 entry orders + 4 legs at expiry
        costs["stt_sell"] = sell_prem * rate_on(entry, STT_SELL)
        costs["stt_exercise"] = ((intr["long_ce"] + intr["long_pe"]) * UNITS
                                 * rate_on(expiry, STT_EXERCISE))
        costs["nse_txn"] = turnover * rate_on(entry, NSE_TXN)
        costs["sebi"] = turnover * SEBI_RATE
        costs["stamp"] = buy_prem * STAMP_RATE
        costs["gst"] = GST * (costs["brokerage"] + costs["sebi"] + costs["nse_txn"])
    out["costs"] = costs
    out["total_costs"] = sum(costs.values())
    out["net_pnl"] = gross - out["total_costs"]
    out["ret_on_margin"] = out["net_pnl"] / margin
    return out


def run(label, slip, with_costs, adx_filter=False):
    rows, skipped_volume, skipped_adx, skipped_log = [], 0, 0, []
    for _, e in entries.iterrows():
        t = build_trade(e)
        if not t["eligible"]:
            skipped_volume += 1
            skipped_log.append((str(t["entry_date"]), t["problems"]))
            continue
        if adx_filter and (t["adx"] is None or t["adx"] > ADX_LIMIT):
            skipped_adx += 1
            continue
        p = price_trade(t, slip, with_costs)
        row = {k: t[k] for k in ("entry_date", "expiry", "settle_day", "dte_cal", "spot", "vix", "adx",
                                 "S_expiry", "short_ce_strike", "long_ce_strike",
                                 "short_pe_strike", "long_pe_strike")}
        for n in ("short_ce", "long_ce", "short_pe", "long_pe"):
            row[f"{n}_close"] = t[f"{n}_close"]
            row[f"{n}_fill"] = p["fills"][n]
        row.update({"credit_close": p["credit_close"], "credit_fill": p["credit_fill"],
                    "gross_pnl": p["gross_pnl"], "total_costs": p["total_costs"],
                    **{f"cost_{k}": v for k, v in p["costs"].items()},
                    "net_pnl": p["net_pnl"], "margin": p["margin"],
                    "ret_on_margin": p["ret_on_margin"]})
        rows.append(row)
    df = pd.DataFrame(rows)
    for col in ("entry_date", "expiry", "settle_day"):
        df[col] = pd.to_datetime(df[col])
    df.to_csv(OUT / f"trades_{label}.csv", index=False)
    return df, skipped_volume, skipped_adx, skipped_log


# ---------------------------------------------------------------- metrics
def max_drawdown(series):
    peak = np.maximum.accumulate(series)
    return float(((peak - series) / peak).max())


def metrics(df):
    d = df.sort_values("expiry").reset_index(drop=True)
    c0 = d["margin"].max()
    equity = np.concatenate([[c0], c0 + d["net_pnl"].cumsum().to_numpy()])
    days = (d["expiry"].iloc[-1] - d["entry_date"].iloc[0]).days
    cagr = (equity[-1] / c0) ** (365 / days) - 1 if equity[-1] > 0 else float("nan")
    wins, losses = d[d["net_pnl"] > 0], d[d["net_pnl"] <= 0]
    worst = d.loc[d["net_pnl"].idxmin()]
    return {
        "traded_weeks": int(len(d)),
        "total_net_pnl": float(d["net_pnl"].sum()),
        "start_capital_C0": float(c0),
        "final_equity": float(equity[-1]),
        "cagr": float(cagr),
        "max_drawdown": max_drawdown(equity),
        "median_weekly_return_on_margin": float(d["ret_on_margin"].median()),
        "mean_weekly_return_on_margin": float(d["ret_on_margin"].mean()),
        "best_week_return_on_margin": float(d["ret_on_margin"].max()),
        "win_rate": float((d["net_pnl"] > 0).mean()),
        "avg_win": float(wins["net_pnl"].mean()) if len(wins) else float("nan"),
        "avg_loss": float(losses["net_pnl"].mean()) if len(losses) else float("nan"),
        "worst_week_pnl": float(worst["net_pnl"]),
        "worst_week_date": str(worst["entry_date"].date()),
        "worst_week_pct_of_margin": float(worst["net_pnl"] / worst["margin"]),
        "total_costs": float(d["total_costs"].sum()),
    }


def split_metrics(df):
    pre = df[df["entry_date"].dt.date <= VIDEO_UPLOAD]
    post = df[df["entry_date"].dt.date > VIDEO_UPLOAD]
    out = {}
    for name, part in (("pre_video", pre), ("post_video", post)):
        out[name] = {"weeks": int(len(part)),
                     "net_pnl": float(part["net_pnl"].sum()),
                     "win_rate": float((part["net_pnl"] > 0).mean()) if len(part) else None,
                     "median_return_on_margin": float(part["ret_on_margin"].median()) if len(part) else None}
    return out


def benchmark(first_entry, last_expiry):
    s = nifty["close"]
    s = s[(s.index >= pd.Timestamp(first_entry)) & (s.index <= pd.Timestamp(last_expiry))]
    days = (s.index[-1] - s.index[0]).days
    cagr = (s.iloc[-1] / s.iloc[0]) ** (365 / days) - 1
    return {"cagr": float(cagr), "max_drawdown": max_drawdown(s.to_numpy()),
            "start": str(s.index[0].date()), "end": str(s.index[-1].date())}


# ---------------------------------------------------------------- main
def main():
    results, skips = {}, {}
    for label, slip, costs, flt in (("run0", 0.0, False, False),
                                    ("run1", SLIPPAGE, True, False),
                                    ("run3", SLIPPAGE, True, True)):
        df, sv, sa, log = run(label, slip, costs, flt)
        results[label] = {"metrics": metrics(df), "split": split_metrics(df),
                          "skipped_zero_volume": sv, "skipped_adx": sa}
        skips[label] = log

    m1 = results["run1"]["metrics"]
    first_entry = pd.read_csv(OUT / "trades_run1.csv", parse_dates=["entry_date"])["entry_date"].min()
    last_expiry = pd.read_csv(OUT / "trades_run1.csv", parse_dates=["expiry"])["expiry"].max()
    bench = benchmark(first_entry, last_expiry)

    post = results["run1"]["split"]["post_video"]
    checks = {
        "claim_median_weekly_return_ge_5pct": m1["median_weekly_return_on_margin"] >= 0.05,
        "viability_cagr_positive": m1["cagr"] > 0,
        "viability_max_drawdown_le_25pct": m1["max_drawdown"] <= 0.25,
        "viability_post_video_profit_positive": post["net_pnl"] > 0,
    }
    checks["viability_gate_passes"] = all(v for k, v in checks.items() if k.startswith("viability_"))

    # data sanity: expiry-day option close vs intrinsic against the index settlement
    diffs = []
    for _, e in entries.iterrows():
        diffs += build_trade(e)["expiry_close_vs_intrinsic"]
    sanity = {"legs_checked": len(diffs),
              "median_abs_diff": float(np.median(diffs)) if diffs else None,
              "max_abs_diff": float(np.max(diffs)) if diffs else None}

    summary = {"results": results, "benchmark_nifty_buy_hold": bench,
               "run1_checks": checks, "settlement_sanity": sanity}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, default=str))

    lines = []
    P = lines.append
    P("IRON CONDOR BACKTEST (Runs 0, 1, 3). Past data, not a recommendation.\n")
    for label, title in (("run0", "Run 0: video baseline, gross"),
                         ("run1", "Run 1: video baseline, net of slippage and costs"),
                         ("run3", "Run 3: Run 1 + skip when ADX(14) > 25")):
        r, m = results[label], results[label]["metrics"]
        P(f"== {title}")
        P(f"Traded weeks {m['traded_weeks']} | skipped (zero volume) {r['skipped_zero_volume']}"
          + (f" | skipped (ADX) {r['skipped_adx']}" if label == "run3" else ""))
        P(f"Total net P&L: Rs {money(m['total_net_pnl'])} on 75 units/week | "
          f"costs Rs {money(m['total_costs'])}")
        P(f"Start capital C0 (largest 1-trade margin): Rs {money(m['start_capital_C0'])} | "
          f"final equity Rs {money(m['final_equity'])}")
        P(f"CAGR {m['cagr']*100:.1f}% | max drawdown {m['max_drawdown']*100:.1f}%")
        P(f"Weekly return on margin: median {m['median_weekly_return_on_margin']*100:.2f}%, "
          f"mean {m['mean_weekly_return_on_margin']*100:.2f}%, best {m['best_week_return_on_margin']*100:.2f}%")
        P(f"Win rate {m['win_rate']*100:.1f}% | avg win Rs {money(m['avg_win'])} | "
          f"avg loss Rs {money(m['avg_loss'])}")
        P(f"Worst week {m['worst_week_date']}: Rs {money(m['worst_week_pnl'])} "
          f"({m['worst_week_pct_of_margin']*100:.1f}% of that week's margin)")
        for part in ("pre_video", "post_video"):
            s = r["split"][part]
            P(f"  {part}: {s['weeks']} weeks, net Rs {money(s['net_pnl'])}, "
              f"win rate {s['win_rate']*100:.1f}%, median return {s['median_return_on_margin']*100:.2f}%")
        P("")
    P(f"Nifty 50 buy and hold ({bench['start']} to {bench['end']}): "
      f"CAGR {bench['cagr']*100:.1f}%, max drawdown {bench['max_drawdown']*100:.1f}% (price index)\n")
    P("== Run 1 checks")
    P(f"Claim (median weekly return on margin >= 5%): {'PASS' if checks['claim_median_weekly_return_ge_5pct'] else 'FAIL'} "
      f"(median {m1['median_weekly_return_on_margin']*100:.2f}%)")
    P(f"Viability: CAGR > 0: {'PASS' if checks['viability_cagr_positive'] else 'FAIL'} | "
      f"max drawdown <= 25%: {'PASS' if checks['viability_max_drawdown_le_25pct'] else 'FAIL'} | "
      f"post-video profit > 0: {'PASS' if checks['viability_post_video_profit_positive'] else 'FAIL'}")
    P(f"Viability gate overall: {'PASS' if checks['viability_gate_passes'] else 'FAIL'}\n")
    P("== Data sanity")
    P(f"Expiry-day option close vs intrinsic (from index settlement) on in-the-money legs: "
      f"{sanity['legs_checked']} legs, median abs diff {sanity['median_abs_diff']}, "
      f"max {sanity['max_abs_diff']}")
    holiday = [(str(e["expiry"].date()), str(settle_day(e["expiry"].date())))
               for _, e in entries.iterrows() if settle_day(e["expiry"].date()) != e["expiry"].date()]
    P(f"Labelled expiry on a holiday, settled on the previous trading day: {len(holiday)} week(s) {holiday}. "
      "Strikes for these weeks used the labelled expiry's day count (spec rule as written).")
    P("\nSkipped weeks (zero volume or missing row), Run 0/1:")
    for d_, why in skips["run1"]:
        P(f"  {d_}: {why}")
    P("\nAssumptions to state with any published result: margin formula (spec section 8), "
      "brokerage charged on all 4 legs at expiry, STT/NSE-fee rates before April 2023 and the start "
      "dates of some later rates are unconfirmed (spec section 9).")
    text = "\n".join(lines)
    (OUT / "summary.txt").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
