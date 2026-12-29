# rumi-crypto2-week

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/madstiro/rumi-crypto2-week/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/madstiro/rumi-crypto2-week/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

Concentrated trend-following crypto perps bot for predicted.gg,
built for make.fun's
[predicted-crypto-week-02](https://make.fun/bounty/predicted-crypto-week-02)
($250, top 50 paid, paper money, seven-day race, ranked by
annualized MPPM at gamma=10; paid places need MPPM > 0).

## Strategy

A paper tournament pays only the top slice, so variance is an
asset — a safe diversified book reliably finishes near par, and
par pays nothing (our race-01 entry beat ~90% of the field at
+0.76% and still missed the +2.05% paid cutoff). But gamma=10
punishes large daily swings and one liquidation floors the score,
so the bot balances concentration with lock-in discipline:

- **Signal:** per name, EMA12/EMA48 trend plus 24h and 72h
  momentum from free public Coinbase hourly closes, divided by the
  name's own 72h hourly volatility so quiet majors and jumpy alts
  rank on one scale. Universe: every USD perpetual predicted.gg
  lists — AAVE, BTC, DOGE, ETH, HYPE, NEAR, SOL, XRP, ZEC. Spot is
  allowed by the rules but unused; perps give shorts and sizing
  freedom. A deadband filters chop.
- **Sizing:** only the top two trends, split about 60/40, gross
  about 110% of equity, single name at most 65%, long or short —
  roughly 1.1x in a 5x-capped venue, so a real move reaches the
  paid zone while liquidation needs a violent adverse day.
- **Profit discipline:** gross drops to 35% at +3.5% (or above the
  live prize-50 cutoff plus a buffer), flatten and latch flat at
  +5.5% (or cutoff + 1.5 points), trailing flatten after a
  1.2-point giveback from a peak of +4% or more. Below $93k gross
  halves, below $88k it quarters. In the last 36 hours a near-par
  book raises gross to 150% to reach the paid line; a book already
  up de-risks instead. Flatten before the deadline.
- **Execution:** tagged market orders (`mf1.<commit8>.<n>`,
  counter persisted atomically before each send), sliced into
  tranches of at most $4,000, quantities floored to the venue
  increment, a 0.6%-of-equity rebalance band against churn,
  hourly runs. A refused order is logged and skipped, never
  replaced with an untagged order.

## Files

- `bot.py` — the live bot (Python 3 stdlib only). Run with
  `CT_API_KEY` and `RACE_COMMIT8` in the environment; `--dry-run`
  prints the plan without ordering, `--flatten` closes everything.
- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to
  `/output/PREDICTED.json`.
- `PREDICTED.json` — bind-by-receipt: handle, resting bind order,
  signed receipt.

No secrets are committed; the agent API key lives only in the
operator's environment.

## Revision notes (29 Dec 2026)

After the first live day the bot was revised in place:

- The profit-lock and de-risk levels now trigger at whichever
  comes first, the fixed percentage or the live prize-50 cutoff
  plus a buffer. The first version took the later of the two,
  which would have held full gross well past the paid line.
- A staleness guard refuses to trade on a frozen price feed:
  if the newest hourly candle is more than 2.5 hours old, that
  symbol is skipped for the run instead of sizing off old data.
- Execution is sliced finer ($4,000 tranches, 0.6%-of-equity
  band) so entries spread over the hour's price path, while
  exits, flips and the final flatten may use up to twenty
  slices so a full-size position always closes in one run.
- Inside the last two hours before the deadline the bot goes
  flat and stays flat; no fresh risk is opened at the bell.
- State (order counter, peak equity, lock latch) is written
  atomically via temp file plus rename, and `--dry-run` no
  longer mutates it.
- Each run logs a one-line book summary (gross, net direction,
  largest name) so exposure can be sanity-checked from logs.
