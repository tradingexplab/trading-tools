# Iron Condor backtest (Nifty weekly options)

⚠ This is a test of a strategy, not a recommendation. A backtest shows what rules would have done on past data. It cannot tell you what they will do next. I'm not a registered advisor and nothing here is investment advice.

A backtest of the Iron Condor strategy from Pushkar Raj Thakur's video "Safe Low Risk Option Trading Strategy | Iron Condor Strategy in Share Market" (uploaded 2023-01-18), on Nifty weekly options, January 2020 to December 2026.

The rules are in [`iron-condor-backtest-spec.md`](iron-condor-backtest-spec.md). They were fixed before the code was run.

## The test in one line

Every Friday close, sell a call and a put at the expected weekly move, buy protection 200 points further out, and hold all four legs to expiry. No stops, no adjustments. 75 units a week.

## Results

| Run | What it is | Weeks traded | Win rate | Net P&L | Max drawdown* |
|---|---|---|---|---|---|
| 0 | Before slippage and costs | 361 | 81.4% | +₹70,463 | 38.8% |
| 1 | After assumed slippage and costs | 361 | 81.4% | −₹54,479 | 70.7% |
| 3 | Run 1, skipping weeks with ADX(14) > 25 | 228 | 82.0% | −₹31,642 | 50.8% |

\*Drawdown is measured against a start capital of ₹1,72,353, the largest single-trade margin in the test. With twice that capital the Run 1 drawdown is smaller. One week (2020-02-28) was skipped for zero volume in the option prices.

The `results/` folder is not stored in this repository. Running `backtest.py` creates it, with `summary.txt` and one trade file per run (`trades_run0.csv`, `trades_run1.csv`, `trades_run3.csv`).

## What is assumed, and what is not

- **Not assumed:** the trades (strikes, prices, expiries) and the Run 0 results, which come from NSE data.
- **Assumed:** slippage of 50 paise per unit on each of the four entry legs, and brokerage charged on all four legs at expiry. These two decide whether Run 1 is a small loss or a small gain.
- The margin formula is my own (spec section 8). Some tax and fee rates before 2023 are unconfirmed (spec section 9).
- Adjustments are not tested. The video says they come in a later video.
- Run 2 (a delta-neutral entry) was dropped and not run, which is why the runs are numbered 0, 1 and 3.

## Reproduce

```
pip install -r requirements.txt
python download_data.py     # fetches NSE data and caches it in ./data (rate-limited, so it takes a while)
python backtest.py          # creates ./results (summary and trade files)
```

`download_data.py` needs network access. `backtest.py` reads only the cached data.

## Data

Raw NSE downloads are not included in this repository. `data/entries.csv` (the weekly entries and strikes) is included. Everything else in `data/` is recreated by `download_data.py`.