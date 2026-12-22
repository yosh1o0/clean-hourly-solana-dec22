#!/usr/bin/env python3
"""Hourly Solana paper-trading bot for the agent-fun/bars-replay/v1 wire.

Paper money only: no network, no keys, no real orders. The bot reads the
hello / batch / done JSON lines on stdin and answers every batch with one
reply line of orders, exactly as the protocol schema describes.

Strategy: a clean equal-weight breadth basket: one transparent signal (volatility-normalised 17-hour momentum, a 6-hour confirmation sign, and a small EMA-gap term; no oscillator overlays) decides membership only, and the top 5 names are held near equal-weight under a 19% cap, re-ranked every 8 bars. Total exposure is driven by market breadth (40-95% invested, capped in a broad slide), with a -9% stop and an 11% trailing cut as the only intra-period exits. Deterministic: no clock, no randomness.
"""
import json
import math
import sys

REBALANCE_EVERY = 8          # hourly bars between full re-ranks
MAX_NAMES = 5                # most positions held at once
NAME_CAP = 0.19             # target weight ceiling per asset (< 25% cap)
BUY_BAND = 0.08              # ignore target drifts smaller than this:
SELL_BAND = 0.07             # fees make small churn a losing trade
INCUMBENT_BONUS = 0.15       # a held name must be beaten, not merely tied
STOP_LOSS = -0.09            # vs position cost, fees included
TRAIL_DROP = 0.11            # fall from peak close while momentum is down
FEED_FROM = 40             # from here, force trades if under 10 sent
SLIPPAGE_BPS = 350           # generous bound so fills are not refused


def log_return(closes, hours):
    """Log return over the last `hours` bars, or all history if shorter."""
    if len(closes) < 2:
        return 0.0
    back = min(hours, len(closes) - 1)
    old = closes[-1 - back]
    if old <= 0 or closes[-1] <= 0:
        return 0.0
    return math.log(closes[-1] / old)


def ema(closes, span):
    if not closes:
        return 0.0
    k = 2.0 / (span + 1)
    value = closes[0]
    for price in closes[1:]:
        value += k * (price - value)
    return value


def hourly_vol(closes, window=23):
    """Stdev of hourly log returns, floored so calm names are not over-sized."""
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])
            if a > 0 and b > 0][-window:]
    if len(rets) < 3:
        return 0.015
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.004)


def rsi(closes, window=14):
    diffs = [b - a for a, b in zip(closes, closes[1:])][-window:]
    if not diffs:
        return 50.0
    gains = sum(d for d in diffs if d > 0) / len(diffs)
    losses = sum(-d for d in diffs if d < 0) / len(diffs)
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + gains / losses)


def score_asset(closes):
    """One comparable number per asset: trend strength, vol-adjusted."""
    vol = hourly_vol(closes, 23)
    # clean book: one transparent signal, no oscillator overlays.
    # Score is plain volatility-normalised 17h momentum plus the
    # sign of the 6h move; sizing (elsewhere) is near equal-weight,
    # so the score only decides membership, not conviction size.
    momentum = log_return(closes, 17) / (vol * math.sqrt(17))
    confirm = 0.35 if log_return(closes, 6) > 0 else -0.35
    fast, slow = ema(closes, 8), ema(closes, 21)
    gap = math.log(fast / slow) / (3.0 * vol) if fast > 0 and slow > 0 else 0.0
    return momentum + confirm + 0.2 * gap, vol


class Bot:
    def __init__(self, hello):
        self.symbols = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.caps = hello["caps"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {name: [] for name in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}
        self.peaks = {}
        self.smoothed = {}         # score memory, damps rank churn
        self.orders_sent = 0
        self.seq = -1

    # -- account helpers -------------------------------------------------
    def position_value(self, symbol):
        held = self.positions.get(symbol)
        bar = self.latest.get(symbol)
        if not held or bar is None:
            return 0
        meta = self.symbols[symbol]
        numerator = held["qty"] * int(bar["c"]) * 10 ** self.quote_scale
        denominator = 10 ** (meta["qty_scale"] + meta["price_scale"])
        return numerator // denominator

    def weight(self, symbol):
        if self.equity <= 0:
            return 0.0
        return self.position_value(symbol) / self.equity

    # -- main decision ---------------------------------------------------
    def on_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            name = bar["symbol"]
            if name not in self.symbols:
                continue
            self.latest[name] = bar
            price = int(bar["c"]) / 10 ** self.symbols[name]["price_scale"]
            if price > 0:
                history = self.closes[name]
                history.append(price)
                del history[:-240]
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: {"qty": int(p["qty"]),
                          "cost": int(p["cost_quote_units"])}
            for p in account["positions"] if int(p["qty"]) > 0
        }
        for name in list(self.peaks):
            if name not in self.positions:
                del self.peaks[name]
        for name in self.positions:
            if self.closes[name]:
                self.peaks[name] = max(self.peaks.get(name, 0.0),
                                       self.closes[name][-1])
        if self.seq < self.warmup or self.equity <= 0:
            return []
        ready = [n for n in self.symbols if len(self.closes[n]) >= 3]
        if len(ready) < 3:
            return []
        scores = {n: score_asset(self.closes[n]) for n in ready}
        due = self.seq % REBALANCE_EVERY == 0 or not self.positions
        if self.seq >= FEED_FROM and self.orders_sent < 10:
            due = True                     # keep the trade-count guardrail fed
        if due:
            orders = self.rebalance(scores)
        else:
            orders = self.risk_exits(scores)
        self.orders_sent += len(orders)
        return orders[: self.caps["max_orders_per_bar"]]

    def target_weights(self, scores):
        # blend fresh scores with the last rebalance's, and make a held
        # name slightly sticky, so noise alone does not rotate the book
        blended = {}
        for name, (value, vol) in scores.items():
            old = self.smoothed.get(name, value)
            blended[name] = (0.45 * value + 0.55 * old, vol)
        self.smoothed = {n: v for n, (v, _) in blended.items()}
        scores = blended
        ranked = sorted(
            scores,
            key=lambda n: scores[n][0]
            + (INCUMBENT_BONUS if n in self.positions else 0.0),
            reverse=True)
        rising = sum(1 for n in scores
                     if log_return(self.closes[n], 11) > 0)
        breadth = rising / len(scores)
        exposure = min(0.95, max(0.40, 0.32 + 0.63 * breadth))
        median_23 = sorted(log_return(self.closes[n], 23) for n in scores)
        if median_23[len(median_23) // 2] < -0.08:
            exposure = min(exposure, 0.45)  # broad slide: mostly cash
        feeding = self.seq >= FEED_FROM and self.orders_sent < 10
        if feeding:
            exposure = max(exposure, 0.50)   # guardrail beats sheltering
        picked = [n for n in ranked[:MAX_NAMES] if feeding or scores[n][0] > -1.0]
        if not picked:
            return {}
        raw = {}
        for name in picked:
            value, vol = scores[name]
            raw[name] = 1.0 / math.sqrt(vol / 0.015)  # equal-weight, vol-tilted only
        weights = {n: exposure * raw[n] / sum(raw.values()) for n in picked}
        # cap each name and hand the excess to the uncapped remainder
        for _ in range(len(picked)):
            excess = sum(w - NAME_CAP for w in weights.values() if w > NAME_CAP)
            if excess <= 0:
                break
            room = [n for n in picked if weights[n] < NAME_CAP]
            if not room:
                weights = {n: min(w, NAME_CAP) for n, w in weights.items()}
                break
            for name in weights:
                weights[name] = min(weights[name], NAME_CAP)
            share = excess / len(room)
            for name in room:
                weights[name] += share
        return weights

    def rebalance(self, scores):
        targets = self.target_weights(scores)
        orders = []
        band = 0.02 if self.seq >= FEED_FROM and self.orders_sent < 10 else None
        for name in sorted(set(targets) | set(self.positions)):
            current = self.weight(name)
            delta = targets.get(name, 0.0) - current
            if delta < -(band or SELL_BAND) and name in self.positions:
                fraction = 1.0 if name not in targets else min(1.0, -delta / current)
                qty = int(self.positions[name]["qty"] * fraction)
                if qty > 0:
                    orders.append(self.sell(name, qty))
            elif delta > (band or BUY_BAND):
                orders.append(self.buy(name, delta, current))
        return [o for o in orders if o is not None]

    def risk_exits(self, scores):
        orders = []
        for name, held in sorted(self.positions.items()):
            value = self.position_value(name)
            if held["cost"] > 0 and value / held["cost"] - 1.0 < STOP_LOSS:
                orders.append(self.sell(name, held["qty"]))
                continue
            peak = self.peaks.get(name, 0.0)
            last = self.closes[name][-1] if self.closes[name] else 0.0
            if peak > 0 and last / peak - 1.0 < -TRAIL_DROP \
                    and scores.get(name, (0.0, 0.0))[0] < 0:
                orders.append(self.sell(name, held["qty"] // 2 or held["qty"]))
        return orders

    # -- order builders --------------------------------------------------
    def buy(self, name, delta, current):
        room = self.caps["max_weight_bps"] / 10000.0 * self.equity \
            - current * self.equity
        spend = int(min(delta * self.equity, room, self.cash * 0.98))
        floor = max(self.min_notional, int(0.008 * self.equity))
        if spend < floor:
            return None
        self.cash -= spend                # later buys share what is left
        return {"side": "buy", "symbol": name,
                "notional_quote_units": str(spend),
                "max_slippage_bps": SLIPPAGE_BPS}

    def sell(self, name, qty):
        return {"side": "sell", "symbol": name, "qty": str(int(qty)),
                "max_slippage_bps": SLIPPAGE_BPS}


def main():
    bot = None
    counter = 0
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = Bot(message)
        elif kind == "batch" and bot is not None:
            orders = []
            for order in bot.on_batch(message):
                counter += 1
                orders.append({"side": order["side"],
                               "client_id": "o%d" % counter,
                               **{k: v for k, v in order.items() if k != "side"}})
            sys.stdout.write(json.dumps(
                {"type": "reply", "seq": message["seq"], "orders": orders},
                separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
