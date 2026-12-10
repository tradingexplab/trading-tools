"""Stage 1: download and cache the data for the Iron Condor backtest.

Reads the rules from iron-condor-backtest-spec.md (sections 1, 3 and 4).
No P&L, no costs, no strategy results here: this only fetches and saves data.

Outputs (in ./data):
  nifty50_daily.csv      date, open, high, low, close   (from 2019-06-01 for ADX warm-up)
  india_vix_daily.csv    date, close
  entries.csv            one row per weekly entry: dates, spot, VIX, strikes
  fno_cache/*.json       raw per-contract responses (reused on re-run)
  failures.csv           weeks that could not be processed, with the reason

Run a quick test first, then the full run:
  python download_data.py --limit 5
  python download_data.py
Safe to stop and re-run: cached responses are reused.
"""

import csv
import json
import math
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from nse import NSE

BASE = Path(__file__).parent
DATA = BASE / "data"
CACHE = DATA / "fno_cache"
CACHE.mkdir(parents=True, exist_ok=True)

SAMPLE_START = date(2020, 1, 1)
LAST_EXPIRY = date(2026, 12, 8)      # latest complete weekly expiry
HISTORY_START = date(2019, 6, 1)     # warm-up for ADX(14)
HISTORY_END = date(2026, 12, 9)
WING = 200
STEP = 50


def round_half_up(x, step=STEP):
    return math.floor(x / step + 0.5) * step


def parse_date(s):
    return datetime.strptime(str(s).strip(), "%d-%b-%Y").date()


def strikes_for(spot, vix, dte_cal):
    """Spec section 4."""
    offset_pct = vix * math.sqrt(dte_cal / 365)
    short_ce = round_half_up(spot * (1 + offset_pct / 100))
    short_pe = round_half_up(spot * (1 - offset_pct / 100))
    return offset_pct, short_ce, short_ce + WING, short_pe, short_pe - WING


def load_series(path, fetch, fields):
    """fields: list of (csv_name, source_key). First entry must be the date."""
    if path.exists():
        with open(path, newline="") as f:
            return {date.fromisoformat(r["date"]): r for r in csv.DictReader(f)}
    rows = fetch()
    out = {}
    for r in rows:
        d = parse_date(r["EOD_TIMESTAMP"])
        out[d] = {name: (d.isoformat() if name == "date" else r[key])
                  for name, key in fields}
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=[n for n, _ in fields])
        w.writeheader()
        for d in sorted(out):
            w.writerow(out[d])
    return out


def fetch_cached(nse, start, end, expiry, opt, strike):
    name = f"{start}_{end}_{expiry or 'any'}_{opt}_{strike}.json"
    path = CACHE / name
    if path.exists():
        return json.loads(path.read_text())
    rows = nse.fetch_historical_fno_data(
        "NIFTY", "optidx", from_date=start, to_date=end,
        expiry=expiry, option_type=opt, strike_price=strike)
    path.write_text(json.dumps(rows))
    return rows


def detect_expiry(nse, entry, spot):
    """Spec section 3: ATM call, no expiry filter, smallest expiry > entry."""
    atm = round_half_up(spot)
    for strike in (atm, atm - STEP, atm + STEP):
        rows = fetch_cached(nse, entry, entry, None, "ce", strike)
        future = sorted({parse_date(r["FH_EXPIRY_DT"]) for r in rows} - {None})
        future = [d for d in future if d > entry]
        if future:
            return min(future), atm
    return None, atm


def fridays(start, end):
    d = start + timedelta(days=(4 - start.weekday()) % 7)
    while d <= end:
        yield d
        d += timedelta(days=7)


def main():
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])

    entries, failures = [], []
    seen_expiries = set()
    t0 = time.time()

    with NSE(download_folder=DATA) as nse:
        nifty = load_series(
            DATA / "nifty50_daily.csv",
            lambda: nse.fetch_historical_index_data("NIFTY 50", HISTORY_START, HISTORY_END),
            [("date", None), ("open", "EOD_OPEN_INDEX_VAL"), ("high", "EOD_HIGH_INDEX_VAL"),
             ("low", "EOD_LOW_INDEX_VAL"), ("close", "EOD_CLOSE_INDEX_VAL")])
        vix = load_series(
            DATA / "india_vix_daily.csv",
            lambda: nse.fetch_historical_vix_data(HISTORY_START, HISTORY_END),
            [("date", None), ("close", "EOD_CLOSE_INDEX_VAL")])
        print(f"Nifty days: {len(nifty)}, VIX days: {len(vix)}")
        trading_days = set(nifty)

        n_done = 0
        try:
            for friday in fridays(SAMPLE_START, LAST_EXPIRY):
                if limit is not None and n_done >= limit:
                    break
                entry = friday
                back = 0
                while entry not in trading_days and back < 6:
                    entry -= timedelta(days=1)
                    back += 1
                try:
                    if entry not in trading_days:
                        raise ValueError("no trading day found within 6 days")
                    spot = float(nifty[entry]["close"])
                    vix_close = float(vix[entry]["close"]) if entry in vix else None
                    if vix_close is None:
                        raise ValueError("no India VIX close for entry date")
                    expiry, atm = detect_expiry(nse, entry, spot)
                    if expiry is None:
                        raise ValueError("no expiry found from ATM call listing")
                    if expiry > LAST_EXPIRY:
                        continue
                    if expiry in seen_expiries:
                        raise ValueError(f"expiry {expiry} already used by an earlier entry")
                    dte = (expiry - entry).days
                    offset, s_ce, l_ce, s_pe, l_pe = strikes_for(spot, vix_close, dte)
                    for opt, k in (("ce", s_ce), ("ce", l_ce), ("pe", s_pe), ("pe", l_pe)):
                        fetch_cached(nse, entry, expiry, expiry, opt, k)
                    seen_expiries.add(expiry)
                    entries.append({
                        "entry_date": entry, "expiry": expiry, "dte_cal": dte,
                        "spot": spot, "vix": vix_close, "offset_pct": round(offset, 4),
                        "atm": atm, "short_ce": s_ce, "long_ce": l_ce,
                        "short_pe": s_pe, "long_pe": l_pe})
                except Exception as exc:
                    failures.append({"friday": friday, "entry": entry,
                                     "reason": f"{type(exc).__name__}: {exc}"})
                n_done += 1
                if n_done % 25 == 0:
                    print(f"{n_done} weeks processed, {len(entries)} ok, "
                          f"{len(failures)} failed, {time.time() - t0:.0f}s")
        finally:
            if entries:
                with open(DATA / "entries.csv", "w", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=list(entries[0]))
                    w.writeheader()
                    w.writerows(entries)
            with open(DATA / "failures.csv", "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=["friday", "entry", "reason"])
                w.writeheader()
                w.writerows(failures)

    print(f"Done: {len(entries)} entries, {len(failures)} failures, "
          f"{time.time() - t0:.0f}s. Files are in {DATA}")


if __name__ == "__main__":
    main()
