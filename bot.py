"""Rumi Crypto2 Week: concentrated crypto perps bot for predicted.gg.

Entry for make.fun's predicted-crypto-week-02 race (28 Dec 2026 -
4 Jan 2027 UTC, $250 over 50 paid places), scored by annualized
MPPM(gamma=10) over eight UTC-day splits; paid places need MPPM > 0.

Strategy, revised 29 Dec 2026 after the first live day:

- A paper tournament pays only the top slice, so variance is an
  asset. Our race-01 conservative 20%-gross book beat ~90% of the
  field and still missed the paid cutoff (+0.76% vs +2.05% needed).
  This race pays 50 places, a wider door, but par still pays
  nothing. The bot therefore concentrates on the two strongest
  trends at about 110% gross (single name <= 65%), long or short.
  That is ~1.1x equity in perps whose venue leverage cap is 5x, so
  liquidation needs a violent adverse move, while a real trend day
  moves equity by percent, not basis points.
- Universe: every USD perpetual predicted.gg lists (verified via
  GET /v1/instruments?asset_class=crypto on 28 Dec 2026): AAVE,
  BTC, DOGE, ETH, HYPE, NEAR, SOL, XRP, ZEC. Spot is allowed but
  unused: perps give shorts and sizing freedom, and the only spot
  order in the entry is the never-filling bind order. Volatile
  names stay in on purpose; race winners held the most volatile
  coin, and the first live day confirmed XRP/DOGE shorts carried
  the book while majors barely moved.
- Signal: hourly Coinbase closes (free, no key), with a staleness
  guard so a frozen feed cannot drive orders. Score is an EMA12/48
  trend plus 6h/24h/72h momentum terms, all divided by the name's
  own 72h hourly volatility (floored) so a quiet major and a jumpy
  alt rank on one scale. Every term shares the trend's sign, so
  strength adds to a position instead of exiting into strength.
  A deadband keeps the book flat in chop.
- Profit discipline (optimal stopping against the field): gross
  drops to 35% once profit reaches the earlier of +3.5% or the
  live prize-50 cutoff plus 0.75 points, and the book flattens
  and latches at the earlier of +5.5% or cutoff plus 1.5 points.
  (The first version used max() here, which locked LATER than the
  cutoff-relative level whenever the cutoff was low; min() is the
  intended "whichever comes first".) A trailing rule flattens
  after a 1.2-point giveback from a peak of +4% or more. The
  leaderboard read is best-effort; failure falls back to the fixed
  thresholds. Gamma=10 punishes giving profit back across daily
  splits, so locking beats squeezing the last move.
- Endgame: inside the last 36 hours, if profit is under +1.5% the
  bot raises gross to 150% (single 85%): a safe finish under the
  paid line pays the same as a blow-up. If profit is healthy, the
  lock rules govern instead. Flatten before the deadline so the
  final split is cash, not a mark at the bell.
- Ruin guard: gross halves below $93,000 and quarters below
  $88,000. One liquidation floors the score at -100, so ruin is
  the outcome to avoid, not an ordinary losing week.
- Execution: hourly, single pass. A position moves only when it
  is more than max($600, 0.6% of equity) from target, flips sign,
  or exits to zero. Moves are sliced into tranches of at most
  $4,000, at most six per symbol per run, $250 minimum: slicing
  keeps any single fill from dominating the book, spreads the
  entry over the hour's price path, and keeps the order count
  comfortably above the race's tagged-order gate without churn
  for its own sake (the band still suppresses noise rebalances).
  Every order is tagged mf1.<commit8>.<n>; the counter, peak
  equity and lock latch persist in a state file outside the repo,
  written atomically (temp file + rename) before each send so a
  crash cannot reuse a tag or corrupt the state. A refused order
  is logged and skipped, never retried in a loop and never
  replaced with an untagged order. `--dry-run` prints the plan,
  orders nothing and does not mutate state; `--flatten` closes
  everything regardless of band.

Wire format (predicted.gg): buys carry notional dollars, sells
carry qty floored to the venue increment, type "market",
time_in_force "gtc". Shorts open by selling qty beyond the held
long. The API sits behind Cloudflare, so it is called via curl;
Coinbase and make.fun are plain urllib.

Environment: CT_API_KEY and RACE_COMMIT8 required;
PREDICTED_API_URL (default https://api.predicted.gg);
BOT_STATE_PATH (state file, keep outside the repo).
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

# Verified 28 Dec 2026 via GET /v1/instruments?asset_class=crypto.
UNIVERSE = ["AAVE", "BTC", "DOGE", "ETH", "HYPE", "NEAR", "SOL", "XRP", "ZEC"]
QTY_INCREMENT = {"AAVE": 0.01, "BTC": 0.00001, "DOGE": 1.0, "ETH": 0.0001,
                 "HYPE": 0.01, "NEAR": 0.1, "SOL": 0.01, "XRP": 1.0,
                 "ZEC": 0.01}
START_EQUITY = 100_000.0
WINDOW_END_UTC = 1799099640  # 2027-01-04T21:54:00Z

BASE_GROSS = 1.10
BASE_SINGLE = 0.65
ENDGAME_GROSS = 1.50
ENDGAME_SINGLE = 0.85
DERISK_GROSS = 0.35
TOP_WEIGHTS = [0.60, 0.40]
DEADBAND = 1.5            # |z| below this = chop, no position
FULL_STRENGTH_AT = 7.0    # |z| at/above this = full weight
MIN_STRENGTH = 0.45
VOL_FLOOR = 0.002         # hourly vol floor for the z denominator
TRANCHE_USD = 4_000.0
MAX_TRANCHES_PER_SYMBOL = 6
MIN_ORDER_USD = 250.0
BAND_FLOOR_USD = 600.0
BAND_FRACTION = 0.006
MAX_CANDLE_AGE_SEC = 2.5 * 3600  # newest hourly candle start

LOCK_PROFIT = 0.055
DERISK_PROFIT = 0.035
TRAIL_ARM = 0.04
TRAIL_GIVEBACK = 0.012
ENDGAME_HOURS = 36
ENDGAME_PROFIT_CEILING = 0.015

STATE_PATH = Path(os.environ.get(
    "BOT_STATE_PATH",
    str(Path.home() / "workspace/makefun/predicted/crypto2-state.json")))


def symbol_for(base: str) -> str:
    if base not in UNIVERSE:
        raise ValueError(f"refusing symbol outside universe: {base}")
    return f"{base}-PERP.HYPERLIQUID"


def api(base_url: str, key: str, path: str, payload: dict | None = None) -> dict:
    cmd = ["curl", "-sS", "--max-time", "30", f"{base_url}{path}",
           "-H", f"Authorization: Bearer {key}",
           "-H", "User-Agent: rumi-crypto2-week/1.1"]
    if payload is not None:
        cmd += ["-X", "POST", "-H", "Content-Type: application/json",
                "-d", json.dumps(payload)]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True)
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"non-JSON reply from {path}: {out.stdout[:200]!r}") from exc


def hourly_closes(base: str, now_utc: float) -> list[float]:
    url = (f"https://api.exchange.coinbase.com/products/{base}-USD"
           "/candles?granularity=3600")
    req = urllib.request.Request(
        url, headers={"User-Agent": "rumi-crypto2-week/1.1"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        rows = json.loads(resp.read().decode())
    if not rows:
        raise ValueError(f"{base}: no candles")
    newest_start = float(rows[0][0])  # rows are newest-first OHLCV
    if now_utc - newest_start > MAX_CANDLE_AGE_SEC:
        raise ValueError(
            f"{base}: stale feed, newest candle "
            f"{(now_utc - newest_start) / 3600:.1f}h old")
    closes = []
    for row in reversed(rows):
        value = float(row[4])
        if math.isfinite(value) and value > 0:
            closes.append(value)
    if len(closes) < 100:
        raise ValueError(f"{base}: only {len(closes)} closes (need >= 100)")
    return closes


def ema(values: list[float], period: int) -> float:
    k = 2.0 / (period + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out


def hourly_vol(values: list[float]) -> float:
    rets = [math.log(values[i] / values[i - 1])
            for i in range(len(values) - 72, len(values))]
    mean = sum(rets) / len(rets)
    return math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))


def score(values: list[float]) -> float:
    """Vol-normalized trend z: EMA trend + momentum, one sign."""
    trend = ema(values, 12) / ema(values, 48) - 1.0
    mom_6h = values[-1] / values[-7] - 1.0
    mom_24h = values[-1] / values[-25] - 1.0
    mom_72h = values[-1] / values[-73] - 1.0
    raw = trend + 0.15 * mom_6h + 0.5 * mom_24h + 0.25 * mom_72h
    return raw / max(hourly_vol(values), VOL_FLOOR)


def live_cutoff_pct() -> float | None:
    """Prize-50 total return (%) from the live board, or None."""
    url = ("https://make.fun/api/competitions/predicted-crypto-week-02"
           "/leaderboard?view=performance")
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "rumi-crypto2-week/1.1"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
        for row in data.get("entries", []):
            if row.get("prize_rank") == 50:
                return float(row["values"]["total_return_pct"])
    except Exception:
        return None
    return None


def plan(equity: float, peak_equity: float, locked: bool,
         scores: dict[str, float], cutoff_pct: float | None,
         now_utc: float, flatten: bool) -> tuple[dict[str, float], str, bool]:
    """Pure target logic (signed USD targets, mode, locked)."""
    targets = {base: 0.0 for base in UNIVERSE}
    profit = equity / START_EQUITY - 1.0
    peak_profit = peak_equity / START_EQUITY - 1.0
    if flatten:
        return targets, "flatten", locked
    if locked:
        return targets, "locked-flat", True

    lock_at, derisk_at = LOCK_PROFIT, DERISK_PROFIT
    if cutoff_pct is not None and cutoff_pct > 0:
        # Whichever comes first: fixed level or cutoff + buffer.
        lock_at = min(LOCK_PROFIT, cutoff_pct / 100.0 + 0.015)
        derisk_at = min(DERISK_PROFIT, cutoff_pct / 100.0 + 0.0075)
    if profit >= lock_at:
        return targets, f"profit-lock (+{profit:.2%} >= {lock_at:.2%})", True
    if peak_profit >= TRAIL_ARM and peak_profit - profit >= TRAIL_GIVEBACK:
        return targets, (f"trailing-lock (peak +{peak_profit:.2%}, "
                         f"now +{profit:.2%})"), True

    hours_left = (WINDOW_END_UTC - now_utc) / 3600.0
    if hours_left <= 2.0:
        # Never open fresh risk at the bell: the last splits should
        # be cash, and an hourly run may be the final one.
        return targets, "pre-deadline-flat", locked
    if profit >= derisk_at:
        gross, single, mode = DERISK_GROSS, BASE_SINGLE, "de-risked"
    elif hours_left <= ENDGAME_HOURS and profit < ENDGAME_PROFIT_CEILING:
        gross, single, mode = ENDGAME_GROSS, ENDGAME_SINGLE, "endgame-variance"
    else:
        gross, single, mode = BASE_GROSS, BASE_SINGLE, "tournament"
    if equity < 88_000.0:
        gross *= 0.25
        mode += "+ruin-guard-quarter"
    elif equity < 93_000.0:
        gross *= 0.5
        mode += "+ruin-guard-half"

    ranked = sorted(
        ((abs(s), base, s) for base, s in scores.items()
         if abs(s) >= DEADBAND),
        reverse=True)
    weights: dict[str, float] = {}
    for rank, (_abs, base, signal) in enumerate(ranked[:len(TOP_WEIGHTS)]):
        strength = max(MIN_STRENGTH, min(1.0, abs(signal) / FULL_STRENGTH_AT))
        weights[base] = math.copysign(
            min(single, gross * TOP_WEIGHTS[rank] * strength), signal)
    total = sum(abs(w) for w in weights.values())
    if total > gross:  # hard gross cap even if weights drift up
        weights = {b: w * gross / total for b, w in weights.items()}
    for base, weight in weights.items():
        targets[base] = weight * equity
    return targets, mode, False


def signed_position_qty(positions: object, symbol: str) -> float:
    rows = positions.get("items", []) if isinstance(positions, dict) else positions
    for row in rows or []:
        if row.get("symbol") != symbol:
            continue
        qty = None
        for field in ("qty", "quantity", "amount", "size"):
            if row.get(field) is not None:
                qty = float(row[field])
                break
        if qty is None:
            return 0.0
        if str(row.get("side", "")).lower() in ("short", "sell") and qty > 0:
            qty = -qty
        return qty
    return 0.0


def load_state() -> dict:
    state = json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else {}
    state.setdefault("counter", 0)
    state.setdefault("peak_equity", START_EQUITY)
    state.setdefault("locked", False)
    return state


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE_PATH)  # atomic: a crash never leaves half a state


def round_qty(base: str, qty: float) -> float:
    inc = QTY_INCREMENT[base]
    return math.floor(qty / inc) * inc


def fmt_qty(qty: float) -> str:
    return f"{qty:.8f}".rstrip("0").rstrip(".")


def place(base_url: str, key: str, commit8: str, state: dict,
          base: str, delta_usd: float, price: float) -> dict:
    state["counter"] += 1
    save_state(state)  # persist before sending: never reuse a tag
    payload = {
        "client_order_id": f"mf1.{commit8}.{state['counter']}",
        "symbol": symbol_for(base),
        "asset_class": "crypto",
        "type": "market",
        "time_in_force": "gtc",
    }
    if delta_usd > 0:
        payload["side"] = "buy"
        payload["notional"] = f"{delta_usd:.2f}"
    else:
        payload["side"] = "sell"
        payload["qty"] = fmt_qty(round_qty(base, abs(delta_usd) / price))
    return api(base_url, key, "/v1/orders", payload)


def place_qty(base_url: str, key: str, commit8: str, state: dict,
              base: str, side: str, qty: float) -> dict:
    state["counter"] += 1
    save_state(state)
    return api(base_url, key, "/v1/orders", {
        "client_order_id": f"mf1.{commit8}.{state['counter']}",
        "symbol": symbol_for(base),
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "qty": fmt_qty(qty),
        "time_in_force": "gtc",
    })


def accepted(result: dict) -> bool:
    order = result.get("order", result)
    return order.get("status") in ("accepted", "filled", "partially_filled")


def book_summary(targets: dict[str, float], equity: float) -> str:
    """One-line exposure summary for the hourly log.

    The operator reads these logs to sanity-check the book at a
    glance: gross exposure as a share of equity, net direction,
    and the largest single name. If gross ever prints above the
    mode's cap, or one name dominates beyond the single-name
    limit, that is a bug to catch from the log before the next
    run rather than from the leaderboard.
    """
    gross = sum(abs(v) for v in targets.values())
    net = sum(targets.values())
    largest_base, largest = max(
        targets.items(), key=lambda kv: abs(kv[1]), default=("-", 0.0))
    direction = "net-long" if net > 0 else "net-short" if net < 0 else "flat"
    return (f"book gross={gross / equity:.1%} {direction} "
            f"net={net / equity:+.1%} largest={largest_base} "
            f"{largest / equity:+.1%} of equity")


def main() -> int:
    flatten = "--flatten" in sys.argv
    dry_run = "--dry-run" in sys.argv
    key = os.environ["CT_API_KEY"]
    commit8 = os.environ["RACE_COMMIT8"]
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        raise ValueError("RACE_COMMIT8 must be 8 lowercase hex chars")
    base_url = os.environ.get(
        "PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
    state = load_state()
    now_utc = time.time()

    account = api(base_url, key, "/v1/account")
    equity = float(account["equity"])
    positions = api(base_url, key, "/v1/positions")
    state["peak_equity"] = max(state["peak_equity"], equity)
    print(f"equity={equity:.2f} peak={state['peak_equity']:.2f} "
          f"profit={equity / START_EQUITY - 1:+.2%} flatten={flatten} "
          f"dry_run={dry_run} counter={state['counter']}")

    prices: dict[str, float] = {}
    scores: dict[str, float] = {}
    for base in UNIVERSE:
        try:
            closes = hourly_closes(base, now_utc)
        except Exception as exc:
            print(f"{base} price fetch failed ({exc})")
            continue
        prices[base] = closes[-1]
        scores[base] = score(closes)
        print(f"{base} price={prices[base]} z={scores[base]:+.3f} "
              f"vol1h={hourly_vol(closes):.4f}")

    cutoff = None if (flatten or dry_run) else live_cutoff_pct()
    if cutoff is not None:
        print(f"live prize-50 cutoff return={cutoff:+.3f}%")
    targets, mode, locked = plan(
        equity, state["peak_equity"], state["locked"], scores,
        cutoff, now_utc, flatten)
    state["locked"] = locked
    if not dry_run:
        save_state(state)
    print(f"mode={mode} locked={locked}")
    print(book_summary(targets, equity))

    band = max(BAND_FLOOR_USD, BAND_FRACTION * equity)
    orders = 0
    for base in UNIVERSE:
        symbol = symbol_for(base)
        held_qty = signed_position_qty(positions, symbol)
        if base not in prices:
            if (flatten or targets[base] == 0.0) and held_qty and not dry_run:
                side = "sell" if held_qty > 0 else "buy"
                try:
                    result = place_qty(base_url, key, commit8, state,
                                       base, side, abs(held_qty))
                    order = result.get("order", result)
                    print(f"  close {side} {symbol} qty={abs(held_qty)} "
                          f"status={order.get('status')}")
                    orders += 1 if accepted(result) else 0
                except Exception as exc:
                    print(f"  close order failed ({exc})")
            continue
        price = prices[base]
        held_usd = held_qty * price
        target = targets[base]
        diff = target - held_usd
        print(f"{base} held_usd={held_usd:+.2f} target_usd={target:+.2f} "
              f"diff={diff:+.2f}")
        sign_flip = held_usd != 0 and target != 0 and (held_usd > 0) != (target > 0)
        exiting = target == 0.0 and held_qty != 0
        if abs(diff) < band and not (sign_flip or exiting or flatten):
            continue
        if dry_run:
            slices = max(1, math.ceil(abs(diff) / TRANCHE_USD))
            print(f"  dry-run would move {diff:+.2f} USD in "
                  f"{min(slices, MAX_TRANCHES_PER_SYMBOL)} slice(s)")
            continue
        remaining = diff
        # Exits/flatten/flips must finish in one run even at full
        # size; only fresh entries are paced by the slice cap.
        slice_cap = 20 if (flatten or exiting or sign_flip) \
            else MAX_TRANCHES_PER_SYMBOL
        for _ in range(slice_cap):
            if abs(remaining) < MIN_ORDER_USD and not (
                    (flatten or exiting) and held_qty != 0 and remaining != 0):
                break
            step = math.copysign(min(TRANCHE_USD, abs(remaining)), remaining)
            step = math.copysign(min(abs(step), 0.20 * equity), step)
            try:
                result = place(base_url, key, commit8, state, base, step, price)
            except Exception as exc:
                print(f"  order refused/failed ({exc}); moving on")
                break
            order = result.get("order", result)
            print(f"  {'buy' if step > 0 else 'sell'} {symbol} "
                  f"usd={abs(step):.2f} status={order.get('status')} "
                  f"filled_qty={order.get('filled_qty')} code={result.get('code')}")
            if not accepted(result):
                break
            orders += 1
            remaining -= step
            held_qty += step / price
            if (flatten or exiting) and abs(held_qty) * price < 1.0:
                break
    print(f"orders_placed={orders} counter={state['counter']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
