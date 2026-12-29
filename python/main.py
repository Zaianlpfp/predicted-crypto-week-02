"""Calm Crypto Compass - live bot for predicted-crypto-week-02.

The race runs on predicted.gg from 2026-12-28T21:54Z to
2027-01-04T21:54Z and is ranked by annualized MPPM at gamma = 10 over
eight UTC-day splits.  That objective rewards a small, steady edge and
punishes variance roughly five times as hard as it rewards drift, so
this bot deliberately trades far below the venue's limits:

* Four Hyperliquid perpetuals (BTC, ETH, SOL, XRP) are held long or
  short with per-symbol caps of 30/20/12/8 percent of equity and a
  70 percent gross cap - effective leverage stays under 1x, so a
  liquidation is practically out of reach and hourly funding stays a
  rounding error next to the trend signal.
* Each symbol's target is its cap times tanh(1.6 * drift / vol),
  where drift blends 6h, 24h and 72h momentum from Kraken's
  public hourly spot candles and vol is realized daily volatility over the
  last 48 hours.  When the 24h and 72h trends disagree the target is
  halved (chop).  A funding guard also halves a target when the
  feed reports extreme funding (>0.03%/hour) against the position.
* The book is built in five rounds of one clip per symbol per
  30-minute tick (20 clips), averaging the entry price and clearing
  the >= 10 fills / >= 80% tagged gates with margin.  A diversified
  18%-of-equity gross floor applies during the build, and a 10% floor
  afterwards while equity is near par, so a quiet tape cannot leave
  the entry flat at the cash floor (paid places need MPPM > 0).
* After the build, a symbol is only traded when it sits more than
  4% of equity from target; one order never exceeds 8% of equity
  (the venue cap is 25%).
* Risk locks: hard stop at -3.5% (flatten and stop for good), profit
  lock scaling exposure to 60% at +2.5%, 30% at +4% and flat at +6%,
  and a trailing halve after a 2.2% give-back from a peak above
  +1.5%.
* Endgame on 2027-01-04: exposure halves from 10:00Z, quarters from
  16:00Z and flattens from 19:00Z, so the final partial split ends
  in cash roughly three hours before the 21:54Z deadline.

Every race order is tagged client_order_id "mf1.<commit8>.<n>" with a
monotonic counter.  State lives in ~/.predicted/crypto-week02-state.json
and the API key in ~/.predicted/crypto-week02.json (or CT_API_KEY);
neither is committed.  A tick is idempotent per 30-minute bucket
(FORCE_TICK=1 overrides) and refuses to order when equity, positions
or prices cannot be read.

Usage:
  RACE_COMMIT8=<8 hex> python3 python/main.py            # one tick
  RACE_COMMIT8=<8 hex> python3 python/main.py --loop     # 30-min ticks
  python3 python/main.py --status                        # read-only
  python3 python/main.py --dry-run                       # targets only
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KRAKEN_API = "https://api.kraken.com/0/public"
# predicted.gg answers 403 to Python's default user agent.
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36"

START_EQUITY = 100_000.0
STOP_EQUITY = 96_500.0  # -3.5% hard stop
CAPS = {  # max |target| per symbol, fraction of equity
    "BTC-PERP.HYPERLIQUID": 0.30,
    "ETH-PERP.HYPERLIQUID": 0.20,
    "SOL-PERP.HYPERLIQUID": 0.12,
    "XRP-PERP.HYPERLIQUID": 0.08,
}
GROSS_CAP = 0.70
BUILD_FLOOR_GROSS = 0.18
STEADY_FLOOR_GROSS = 0.10
BUILD_ROUNDS = 5  # 5 rounds x 4 symbols = 20 build clips
REBALANCE_BAND = 0.04  # fraction of equity
MAX_CLIP_FRAC = 0.08  # per order, fraction of equity (venue cap 0.25)
MIN_ORDER_USD = 250.0
RACE_END = datetime(2027, 1, 4, 21, 54, tzinfo=timezone.utc)
STATE_PATH = Path.home() / ".predicted" / "crypto-week02-state.json"
KEY_PATH = Path.home() / ".predicted" / "crypto-week02.json"


def api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    return json.loads(KEY_PATH.read_text(encoding="utf-8"))["api_key"]


def http_json(method: str, url: str, payload: dict | None = None,
              auth: bool = False) -> dict | list:
    # curl, not urllib: predicted.gg 403s Python's default user agent.
    cmd = ["curl", "-sS", "-A", UA, "-H", "Accept: application/json",
           "-H", "Content-Type: application/json", "-X", method]
    if auth:
        cmd += ["-H", f"Authorization: Bearer {api_key()}"]
    cmd.append(url)
    if payload is not None:
        cmd += ["-d", json.dumps(payload)]
    cmd += ["-w", "\n%{http_code}"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(f"curl {method} {url} failed: {out.stderr[:300]}")
    body, _, code = out.stdout.rpartition("\n")
    if not code.startswith("2"):
        # Raising (instead of returning an empty account) keeps the
        # sequence and build state un-advanced, so the clip retries.
        raise RuntimeError(f"{method} {url} HTTP {code}: {body[:300]}")
    return json.loads(body)


def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"seq": 0, "build_rounds": {}, "stopped": False,
            "peak_equity": START_EQUITY, "last_bucket": None, "log": []}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


def equity_and_positions() -> tuple[float, dict]:
    acct = http_json("GET", f"{API}/v1/account", auth=True)
    equity = float(acct.get("equity") or 0)
    if not math.isfinite(equity) or equity <= 0:
        raise RuntimeError(f"implausible equity {equity} from /v1/account")
    pos = http_json("GET", f"{API}/v1/positions", auth=True)
    positions = {item["symbol"]: item for item in pos.get("items", [])}
    return equity, positions


def position_notional(pos: dict | None, price: float | None) -> float:
    """Signed USD notional of a position (negative = short)."""
    if not pos:
        return 0.0
    qty = float(pos.get("qty") or 0)
    mv = pos.get("market_value")
    if mv is not None and float(mv) != 0:
        return math.copysign(abs(float(mv)), qty if qty != 0 else float(mv))
    return qty * price if price else 0.0


def drift_and_vol(closes: list[float]) -> tuple[float, float, float]:
    """(estimated daily drift, realized daily vol, 24h momentum)."""
    mom6 = closes[-1] / closes[-7] - 1.0
    mom24 = closes[-1] / closes[-25] - 1.0
    mom72 = closes[-1] / closes[-73] - 1.0 if len(closes) >= 73 else mom24
    drift = 0.50 * mom24 + 0.30 * (mom72 / 3.0) + 0.20 * (mom6 * 2.0)
    if mom24 * mom72 < 0:
        drift *= 0.5  # short and long trends disagree: chop, size down
    rets = [math.log(closes[i] / closes[i - 1])
            for i in range(max(1, len(closes) - 48), len(closes))]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / max(1, len(rets) - 1)
    vol_daily = min(0.09, max(0.008, math.sqrt(var) * math.sqrt(24)))
    return drift, vol_daily, mom24


def fetch_market() -> dict[str, dict]:
    """Per-symbol {price, funding, drift, vol_daily, mom24} (Kraken spot).

    predicted.gg sends no market prices, so the signal reads Kraken's
    public hourly OHLC for the spot pair behind each perpetual.  Spot
    and perp track each other closely at this horizon; funding is not
    in the feed and stays 0, which simply disables the funding guard.
    """
    market: dict[str, dict] = {}
    for symbol in CAPS:
        coin = symbol.split("-PERP.")[0]
        pair = f"{coin}/USD"
        doc = http_json("GET", f"{KRAKEN_API}/OHLC?pair={pair}&interval=60")
        rows = (doc.get("result") or {}).get(pair) or []
        closes = [float(r[4]) for r in rows if float(r[4]) > 0][-97:]
        if len(closes) < 30:
            raise RuntimeError(f"insufficient Kraken data for {symbol}")
        drift, vol_daily, mom24 = drift_and_vol(closes)
        market[symbol] = {"price": closes[-1], "funding": 0.0, "drift": drift,
                          "vol_daily": vol_daily, "mom24": mom24}
    return market


def apply_caps(targets: dict[str, float]) -> dict[str, float]:
    """Clamp each symbol to its cap, then scale gross down to the cap."""
    out = {s: math.copysign(min(abs(v), CAPS[s]), v) for s, v in targets.items()}
    gross = sum(abs(v) for v in out.values())
    if gross > GROSS_CAP:
        out = {s: v * GROSS_CAP / gross for s, v in out.items()}
    return out


def target_fractions(market: dict, building: bool, equity: float,
                     peak: float, now: datetime) -> tuple[dict, float, str]:
    """Signed target notional per symbol as a fraction of equity."""
    targets = {}
    for symbol, cap in CAPS.items():
        m = market[symbol]
        frac = cap * math.tanh(1.6 * m["drift"] / m["vol_daily"])
        if frac * m["funding"] > 0 and abs(m["funding"]) > 0.0003:
            frac *= 0.5  # paying extreme funding to hold this side
        targets[symbol] = frac
    targets = apply_caps(targets)
    gross = sum(abs(v) for v in targets.values())

    floor = BUILD_FLOOR_GROSS if building else (
        STEADY_FLOOR_GROSS if equity >= 99_500 else 0.0)
    if 0 < gross < floor:
        targets = apply_caps({s: v * floor / gross for s, v in targets.items()})
    elif gross == 0 and floor > 0:
        sign = 1.0 if market["BTC-PERP.HYPERLIQUID"]["mom24"] >= 0 else -1.0
        weights = {"BTC-PERP.HYPERLIQUID": 0.45, "ETH-PERP.HYPERLIQUID": 0.30,
                   "SOL-PERP.HYPERLIQUID": 0.15, "XRP-PERP.HYPERLIQUID": 0.10}
        targets = {s: sign * floor * w for s, w in weights.items()}

    scale, why = 1.0, "signal"
    if equity >= 106_000:
        scale, why = 0.0, "profit-lock +6% flatten"
    elif equity >= 104_000:
        scale, why = 0.3, "profit-lock +4%"
    elif equity >= 102_500:
        scale, why = 0.6, "profit-lock +2.5%"
    if peak >= 101_500 and equity < peak * 0.978:
        scale, why = min(scale, 0.5), "trailing drawdown halve"
    hours_left = (RACE_END - now).total_seconds() / 3600.0
    if hours_left <= 2.9:  # from 2027-01-04T19:00Z
        scale, why = 0.0, "endgame flatten"
    elif hours_left <= 5.9:  # from 16:00Z
        scale, why = min(scale, 0.25), "endgame quarter"
    elif hours_left <= 11.9:  # from 10:00Z
        scale, why = min(scale, 0.5), "endgame half"
    return {s: v * scale for s, v in targets.items()}, scale, why


def clip_size(diff: float, equity: float, building: bool,
              rounds_left: int) -> float:
    """One order's signed notional toward closing `diff` to target."""
    if building and rounds_left > 0:
        clip = diff / rounds_left
    else:
        clip = math.copysign(min(abs(diff), max(0.03 * equity, abs(diff) / 2.0)), diff)
    return math.copysign(min(abs(clip), MAX_CLIP_FRAC * equity), clip)


def place(state: dict, commit8: str, payload: dict, note: str) -> dict:
    state["seq"] += 1
    payload["client_order_id"] = f"mf1.{commit8}.{state['seq']}"
    try:
        resp = http_json("POST", f"{API}/v1/orders", payload, auth=True)
    except Exception:
        save_state(state)  # burn the sequence number; never reuse an id
        raise
    order = resp.get("order", {})
    entry = {"ts": datetime.now(timezone.utc).isoformat(), "note": note,
             "client_order_id": payload["client_order_id"],
             "symbol": payload["symbol"], "side": payload["side"],
             "notional": payload.get("notional"), "qty": payload.get("qty"),
             "status": order.get("status"), "order_id": order.get("id")}
    state["log"].append(entry)
    save_state(state)
    print(json.dumps(entry))
    return resp


def flatten(state: dict, commit8: str, positions: dict, note: str) -> None:
    """Close every race position with one exact-quantity order each."""
    for symbol, pos in list(positions.items()):
        if symbol not in CAPS:
            continue
        qty = float(pos.get("qty") or 0)
        if qty == 0:
            continue
        place(state, commit8,
              {"symbol": symbol, "asset_class": "crypto",
               "side": "sell" if qty > 0 else "buy", "type": "market",
               "qty": f"{abs(qty):.8f}".rstrip("0").rstrip("."),
               "time_in_force": "gtc"}, note)


def tick(commit8: str, dry_run: bool = False) -> None:
    now = datetime.now(timezone.utc)
    state = load_state()
    bucket = int(now.timestamp()) // 1800
    if (not dry_run and state.get("last_bucket") == bucket
            and os.environ.get("FORCE_TICK") != "1"):
        print(f"{now.isoformat()} bucket {bucket} already ticked; no orders")
        return
    equity, positions = equity_and_positions()  # raises -> no orders
    state["peak_equity"] = max(state.get("peak_equity", START_EQUITY), equity)
    print(f"{now.isoformat()} equity={equity:.2f} positions="
          f"{ {s: p.get('qty') for s, p in positions.items()} }")

    if now >= RACE_END:
        print("race window over; no orders")
        return
    if state.get("stopped"):
        print("stopped earlier (hard stop / profit lock); no orders")
        if not dry_run:
            state["last_bucket"] = bucket
            save_state(state)
        return
    if equity < STOP_EQUITY:
        print(f"HARD STOP equity {equity:.2f} < {STOP_EQUITY:.0f}")
        if not dry_run:
            state["stopped"] = True
            flatten(state, commit8, positions, "hard-stop -3.5%")
            state["last_bucket"] = bucket
            save_state(state)
        return

    market = fetch_market()  # raises -> tick skipped, state un-advanced
    rounds = state.setdefault("build_rounds", {})
    building = any(rounds.get(s, 0) < BUILD_ROUNDS for s in CAPS)
    targets, scale, why = target_fractions(
        market, building, equity, state["peak_equity"], now)
    print(f"targets({why}, scale={scale})="
          f"{ {s: round(v, 4) for s, v in targets.items()} } "
          f"drift={ {s: round(market[s]['drift'], 4) for s in CAPS} } "
          f"vol={ {s: round(market[s]['vol_daily'], 4) for s in CAPS} }")
    if dry_run:
        return

    if scale == 0.0:
        flatten(state, commit8, positions, why)
        if equity >= 106_000:
            state["stopped"] = True
        state["last_bucket"] = bucket
        save_state(state)
        return

    for symbol in CAPS:
        current = position_notional(positions.get(symbol), market[symbol]["price"])
        diff = targets[symbol] * equity - current
        done = rounds.get(symbol, 0)
        in_build = building and done < BUILD_ROUNDS
        if not in_build and abs(diff) < REBALANCE_BAND * equity:
            continue
        clip = clip_size(diff, equity, in_build, BUILD_ROUNDS - done)
        if abs(clip) < MIN_ORDER_USD:
            if in_build:  # already at target; the round still counts
                rounds[symbol] = done + 1
                save_state(state)
            continue
        try:
            place(state, commit8,
                  {"symbol": symbol, "asset_class": "crypto",
                   "side": "buy" if clip > 0 else "sell", "type": "market",
                   "notional": f"{abs(clip):.2f}", "time_in_force": "gtc"},
                  f"build round {done + 1}/{BUILD_ROUNDS}" if in_build else "rebalance")
        except Exception as exc:
            print(f"{symbol} order failed, will retry next tick: {exc}",
                  file=sys.stderr)
            continue
        if in_build:
            rounds[symbol] = done + 1
            save_state(state)

    state["last_bucket"] = bucket
    save_state(state)


def main() -> int:
    if "--status" in sys.argv:
        equity, positions = equity_and_positions()
        state = load_state()
        print(json.dumps({"equity": equity, "positions": positions,
                          "seq": state.get("seq"),
                          "build_rounds": state.get("build_rounds"),
                          "stopped": state.get("stopped"),
                          "peak_equity": state.get("peak_equity")}, indent=2))
        return 0
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if "--dry-run" in sys.argv:
        tick(commit8 or "00000000", dry_run=True)
        return 0
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        print("RACE_COMMIT8 must be the first 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    if "--loop" in sys.argv:
        while True:
            try:
                tick(commit8)
            except Exception as exc:  # keep the week alive through API hiccups
                print(f"tick error: {exc}", file=sys.stderr)
            time.sleep(1800)
    tick(commit8)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
