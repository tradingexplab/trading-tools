# Iron Condor backtest: final rule spec (Nifty weekly)

Source video: "Safe Low Risk Option Trading Strategy | Iron Condor Strategy in Share Market" (Pushkar Raj Thakur), uploaded 2023-01-18.

Labels used below:
- [video] taken from the video
- [added] my addition, not in the video
- [confirmed] checked against a source (Zerodha pages, SEBI/NSE notices)
- [assumed] a modelling choice, not confirmed
- [unconfirmed] a rate or date that was not found in a source

The rules below were fixed before the backtest code was run.

---

## 1. Data

| Need | Source | Status |
|---|---|---|
| Option close, volume, expiry | `nse` package (v5.2.1), `fetch_historical_fno_data("NIFTY", "optidx", ...)`, one request per contract | [confirmed] works on 2020, 2022, 2023 and 2025 test dates |
| Nifty 50 daily OHLC (spot, ADX, expiry-day settlement) | `fetch_historical_index_data("NIFTY 50", ...)` | [confirmed] works (Dec 2022 test) |
| India VIX daily close | `fetch_historical_vix_data(...)`, field `EOD_CLOSE_INDEX_VAL` | [confirmed] works (Dec 2022 test) |

- Not used: F&O bhavcopy. `fno_bhavcopy` is UDiFF-only and has no file for 2022-12-23, so it can't cover the full sample.
- Not needed: eod2 (Nifty history comes from the same package).
- Fields: close = `FH_CLOSING_PRICE`; volume = `FH_TOT_TRADED_QTY` (units); expiry = `FH_EXPIRY_DT`. Do not use `FH_SETTLE_PRICE` (see section 6).
- Lot size (`FH_MARKET_LOT`) was 75 in Jan 2020, 50 in 2022-2023 and 75 in 2025. Not needed with fixed units.
- Cache every response to disk. Measured speed: about 0.37 s per request (the package limits NSE calls to 3 per second).

## 2. Date range and split

- Full sample: 2020-01-01 to the latest complete weekly expiry in 2026.
- Pre-video: 2020-01-01 to 2023-01-18. Post-video: 2023-01-19 onward.
- The split is for reporting only. Nothing is tuned on either side.

## 3. Entry

- Entry day: Friday, at the EOD close. [video]
- If Friday is an NSE holiday, use the previous trading day's close. [added]
- Expiry: query the ATM call (strike = round_half_up(Spot / 50) * 50) on the entry day with no expiry filter. Expiry = the smallest `FH_EXPIRY_DT` strictly greater than the entry date. Never hard-code Thursday or Tuesday. [added] Tested [confirmed]: 2022-12-23 gives 29-Dec-2022; 2023-03-24 lists 29-Mar-2023 (holiday-shifted); 2025-09-26 gives 30-Sep-2025 (Tuesday era).
- `DTE_cal = (expiry date - entry date).days`.
- At most one entry per unique expiry date.
- Spot = Nifty 50 close on the entry day. VIX = India VIX close on the entry day (same-day EOD, no look-ahead).

## 4. Strikes

```
offset_pct = VIX * sqrt(DTE_cal / 365)
short_CE   = round_half_up(Spot * (1 + offset_pct/100) / 50) * 50
short_PE   = round_half_up(Spot * (1 - offset_pct/100) / 50) * 50
long_CE    = short_CE + 200
long_PE    = short_PE - 200
```

- [video] for the structure: sell at the expected weekly move, buy 200 points further out. The video's VIX / 7.2 is the 7-day case of this formula.
- [added] for scaling by DTE, because the Thursday-to-Tuesday expiry change makes the hold 6 days, 4 days or other lengths.
- Rounding is half-up to the nearest 50. Do not use banker's rounding.
- Unit-test example: Spot 18,000 with an offset of 2.0% gives short CE 18,350 and short PE 17,650 (matches the video).
- The baseline is named "Equidistant VIX-Offset Iron Condor". It is not delta-neutral (rounding and skew).

## 5. Eligibility and fills

- All 4 legs must have a row on the entry day with volume (`FH_TOT_TRADED_QTY`) > 0. A missing row counts as zero volume. Otherwise skip the week. Report the count and percentage of skipped weeks.
- Entry price for each leg = `FH_CLOSING_PRICE` (the exchange's official close, not the 3:30 PM last trade). Short legs are sold, long legs bought. [assumed]
- Slippage (Run 1 onward): 0.50 rupees per unit per leg on the 4 entry legs only, against us (sell at close - 0.50, buy at close + 0.50). Expiry is cash settlement, so no exit slippage. [assumed]
- Net credit per unit = sum of short fills - sum of long fills.

## 6. Exit

- Hold all 4 legs to expiry. No stop, no target, no adjustment. [video: no rule given]
- Settlement value per leg = intrinsic value against the Nifty 50 close on the expiry date, taken from index history (call: max(0, S - K); put: max(0, K - S)).
- Do not use `FH_SETTLE_PRICE` for this: on the 2022-12-29 expiry-day row it equalled the index close (18,191), but on a 2020-01-16 expiry-day row it was 0.
- P&L per unit = net credit - (short intrinsic - long intrinsic).
- Dropped: the Iron Fly adjustment. The video defers adjustments to a later video, so they are out of scope.

## 7. Position size and capital

- Fixed 75 units every traded week, no compounding. [added]
- 75 units is a normalised model size. It is not a whole number of lots in every era (lot sizes have been 25, 50, 65 and 75), so it is not a tradable size in all periods.
- `M_t = margin_per_unit_t * 75`.
- `C_0 = max(M_t)` over all traded weeks.
- Equity: `E_t = C_0 + cumulative net P&L`. Skipped weeks add 0.

## 8. Margin per unit [assumed]

```
margin_per_unit = (200 - net_credit) + 0.04 * Spot    if expiry date <  2024-11-20
margin_per_unit = (200 - net_credit) + 0.08 * Spot    if expiry date >= 2024-11-20
```

- net_credit here uses closing prices (no slippage), the same in every run.
- Calibration against the video: at Spot 18,000, wing 200, credit 45, the formula gives 875 per unit. The video's own figure is about 944 per unit (₹17,00,000 / 36 lots / 50 units).
- [confirmed] An additional 2% ELM applies to short index options on expiry day from 2024-11-20.
- [unconfirmed] The 2% base ELM per short leg is my assumption. Broker notices list a higher ELM (3%, and 5% on expiry day) for deep OTM contracts. If the short strikes count as deep OTM, this formula understates margin.
- Margin is only the denominator for returns. Report results with this assumption stated.

## 9. Costs (Run 1 onward)

Per trade, 75 units, turnover = units x fill price.

| Item | Rule | Status |
|---|---|---|
| Brokerage | 20 rupees per order: 4 entry orders, plus 20 per leg at expiry for all 4 legs | Rate [confirmed]. Charge on expired contracts per Zerodha's page text. Exact per-leg treatment [assumed] |
| STT, sell side, on premium of the 2 short legs at entry | by entry date: through 2023-03-31: 0.05% [unconfirmed]; 2023-04-01 to 2024-09-30: 0.0625% [rate confirmed, start date unconfirmed]; 2024-10-01 to 2026-03-31: 0.10% [confirmed]; from 2026-04-01: 0.15% [confirmed] | see left |
| STT on exercise, on intrinsic value of long wings finishing ITM | by expiry date: before 2026-04-01: 0.125%; from 2026-04-01: 0.15% | [confirmed] for the 2024 to 2026 change; earlier years [assumed] same |
| STT on short legs expiring | none extra | [confirmed] |
| NSE transaction charge on entry premium turnover (4 legs) | through 2023-03-31: 0.053% [unconfirmed]; 2023-04-01 to 2024-09-30: 0.0495% [confirmed for the period just before Oct 2024; start unconfirmed]; 2024-10-01 to 2024-12-31: 0.03503% [confirmed]; from 2025-01-01: 0.03553% [current rate confirmed, start date unconfirmed] | see left |
| SEBI fee | 10 rupees per crore of entry premium turnover | [confirmed] current; history [assumed] flat |
| Stamp duty | 0.003% on buy-side premium (2 long legs) | [confirmed] current; history [assumed] flat |
| GST | 18% on (brokerage + SEBI fee + NSE charge) | [confirmed] |

The unconfirmed items change costs by rupees per trade.

## 10. Runs (locked, no post-hoc tuning)

- **Run 0 (video baseline, gross):** sections 3 to 8, zero costs and zero slippage.
- **Run 1 (video baseline, net):** Run 0 trades, with section 5 slippage and section 9 costs.
- **Run 2 (delta-neutral entry): dropped from this test.** The rule below is kept for reference only. It was not run.
  - For each leg: solve implied volatility from `FH_CLOSING_PRICE` with Black-Scholes. S = spot, T = DTE_cal / 365, r = 0.065, no dividends. Call delta = N(d1); put delta = N(d1) - 1.
  - `delta_net = -delta(short CE) - delta(short PE) + delta(long CE) + delta(long PE)`, per unit.
  - If any leg's close is not above intrinsic value (volatility not solvable), skip the week and log it in Run 2's own counter. [assumed]
  - While `|delta_net| > 0.05` and fewer than 4 shifts have been made: the "heavier" side is the short leg with the larger absolute delta. Shift that short strike 50 points further OTM and move its wing by the same 50, keeping the 200-point width.
  - Before each shift, the candidate short and wing strikes must exist with volume > 0 and close > intrinsic. If not, stop shifting and keep the last valid set.
  - If `|delta_net|` is still above 0.05 after 4 shifts, keep that position; do not skip.
  - Final gate: all 4 final legs must have volume > 0, otherwise skip and log in Run 2's counter.
- **Run 3 (sideways filter) [added, not in the video]:** Run 1, but skip the week when daily Nifty 50 ADX(14) > 25 at the entry-day close. Wilder smoothing, daily OHLC from the `nse` package (section 1).

## 11. Metrics and pass/fail (Run 1 only)

Metrics: weekly net return = net P&L (75 units, all costs) / M_t. Also report win rate, average win and loss, worst week, and skipped weeks (count and %).
- Median is over traded weeks only.
- CAGR = (E_final / C_0)^(365 / calendar days) - 1, from the first entry to the last expiry.
- Max drawdown = max over t of (running peak E - E_t) / running peak E.

Checks:
1. **Video claim check ("5% to 7% weekly"):** median weekly return on margin >= 5.0%. Expected to fail by construction: a week's best case is credit / margin, about 4.3% on the video's own figures (73,000 / 17,00,000) and about 5.1% on the section 8 formula.
2. **"Worth trading" gate, all three required:**
   - Net CAGR > 0 on C_0.
   - Max drawdown <= 25.0% (running-peak definition above).
   - Net profit > 0 from 2023-01-19 through the latest 2026 expiry.
3. **Benchmark:** report Run 1's CAGR and max drawdown next to Nifty 50 buy and hold (price index) over the same dates.

Any extra variant tried later must be labelled as new and counted as an extra test.

## 12. Notes

1. Data checks: done (section 1).
2. The margin formula (section 8) and the unconfirmed cost rows (section 9) stay labelled as assumptions in any published result.
3. Download estimate (not measured): about 5 requests per week (1 expiry lookup + 4 legs) for Runs 0, 1 and 3, which share the same trades. With roughly 360 weeks at 0.37 s per request, that is about 11 minutes.
