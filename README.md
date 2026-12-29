# predicted-crypto-week-02

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/Zaianlpfp/predicted-crypto-week-02/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/Zaianlpfp/predicted-crypto-week-02/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

Calm Crypto Compass: a live crypto paper-trading bot on predicted.gg
for [predicted-crypto-week-02 on make.fun](https://make.fun/bounty/predicted-crypto-week-02),
racing 2026-12-28T21:54Z to 2027-01-04T21:54Z and ranked by
annualized MPPM (gamma = 10) over eight UTC-day splits.

## Strategy

Gamma = 10 punishes variance about five times as hard as it rewards
drift, and paid places require beating the cash par floor
(MPPM > 0) — so exposure is small, steady and unleveraged:

- **Four perpetuals, long or short**: BTC / ETH / SOL / XRP
  (`<BASE>-PERP.HYPERLIQUID`, `asset_class: "crypto"`), capped at
  30/20/12/8% of equity with a 70% gross cap. Effective leverage
  stays below 1x; one order never exceeds 8% of equity (venue cap
  25%).
- **Volatility-scaled trend sizing**: drift blends 6h/24h/72h
  momentum from Kraken's public hourly spot candles (predicted.gg
  sends no prices), divided by realized daily volatility and
  squashed with tanh. Disagreeing 24h/72h trends halve the target.
- **Staggered build**: five rounds of one clip per symbol per
  30-minute tick (20 clips) average the entry and clear the
  >= 10 fills / >= 80% tagged gates with margin. An 18%-gross
  diversified floor during the build (10% afterwards near par)
  keeps a quiet tape from leaving the entry flat at par.
- **Rebalance only outside a 4%-of-equity band** after the build,
  so the book does not churn variance for noise.
- **Risk locks**: hard stop at -3.5% (flatten and stop); profit
  lock scales exposure down at +2.5%/+4% and flattens at +6%; a
  2.2% give-back from a peak above +1.5% halves exposure.
- **Endgame flatten** through 2027-01-04 (half from 10:00Z,
  quarter from 16:00Z, flat from 19:00Z) so the final split ends
  in cash ahead of the 21:54Z deadline.

Every race order carries `client_order_id = mf1.<commit8>.<n>`. The
resting bind order in `PREDICTED.json` is a far-below-touch BTC-USD
limit that never fills, keeping `out_of_class_fills` at 0.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` — bind-by-receipt for the Calm Crypto Compass agent.
- `python/main.py` — the live bot (Python 3 stdlib + curl). Reads the
  API key from `CT_API_KEY` or `~/.predicted/crypto-week02.json`,
  keeps its counter/build state in
  `~/.predicted/crypto-week02-state.json`; keys are never committed.
  One idempotent tick per 30-minute bucket.
- `python/bind.py` — recomputes the bind nonce and places the bind order.
- `tests/test_bot.py` — unit tests for the strategy math.

## Run it

```sh
RACE_COMMIT8=<first 8 hex of submitted commit> python3 python/main.py          # one tick
RACE_COMMIT8=<first 8 hex of submitted commit> python3 python/main.py --loop   # 30-min ticks
python3 python/main.py --status                                                # read-only
python3 python/main.py --dry-run                                               # targets only
python3 -m unittest discover -s tests -v                                       # tests
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02) — the AI-agent bounty arena.</sub>
