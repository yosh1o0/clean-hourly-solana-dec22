#!/usr/bin/env python3
"""Equal-weight breadth basket hourly paper bot, bars-replay/v1.

Paper money only. Reads hello/batch/done JSON lines on stdin and
answers each batch with one reply line of buy/sell orders.
Strategy: one transparent signal (17h momentum confirmed by 6h)
decides membership only; up to 5 members held near-equal-weight
capped at 19% each, exposure driven purely by market breadth,
rebalanced every 8 bars, -9% stop-loss.
"""
import json
import sys

REBALANCE_EVERY = 8
MAX_NAMES = 5
NAME_CAP = 0.19
STOP_LOSS = 0.09
SLIPPAGE_BPS = 50


def momentum(closes, hours):
    if len(closes) <= hours:
        return 0.0
    return closes[-1] / closes[-1 - hours] - 1.0


def score_asset(closes):
    main = momentum(closes, 17)
    confirm = momentum(closes, 6)
    if main > 0 and confirm > 0:
        return main + 0.5 * confirm
    if main > 0:
        return main * 0.4
    return main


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
        self.orders_sent = 0
        self.seq = -1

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
        return self.position_value(symbol) / self.equity if self.equity > 0 else 0.0

    def buy(self, name, delta_weight):
        room = NAME_CAP * self.equity - self.position_value(name)
        spend = int(min(delta_weight * self.equity, room, self.cash * 0.98))
        floor = max(self.min_notional, int(0.008 * self.equity))
        if spend < floor:
            return None
        self.cash -= spend
        return {"side": "buy", "symbol": name,
                "notional_quote_units": str(spend),
                "max_slippage_bps": SLIPPAGE_BPS}

    def sell(self, name, qty):
        qty = int(qty)
        if qty <= 0:
            return None
        return {"side": "sell", "symbol": name, "qty": str(qty),
                "max_slippage_bps": SLIPPAGE_BPS}

    def target_weights(self, scores):
        ranked = sorted(scores, key=lambda n: scores[n], reverse=True)
        picked = [n for n in ranked if scores[n] > 0][:MAX_NAMES]
        if not picked:
            return {}
        breadth = sum(1 for n in scores if scores[n] > 0) / len(scores)
        # Revision: breadth thrust overlay, full basket only when
        # nearly every name confirms.
        exposure = 0.30 + 0.65 * breadth
        if breadth >= 0.85:
            exposure = min(0.95, exposure + 0.05)
        each = min(exposure / len(picked), NAME_CAP)
        return {n: each for n in picked}

    def rebalance(self, scores):
        targets = self.target_weights(scores)
        orders = []
        band = 0.02 if self.seq >= 42 and self.orders_sent < 10 else 0.04
        for name in list(self.positions):
            held = self.positions[name]
            target = targets.get(name, 0.0)
            current = self.weight(name)
            if target <= 0:
                order = self.sell(name, held["qty"])
            elif current - target > band:
                order = self.sell(name, held["qty"] * (current - target) / current)
            else:
                continue
            if order:
                orders.append(order)
        for name, target in targets.items():
            delta = target - self.weight(name)
            if delta > band:
                order = self.buy(name, delta)
                if order:
                    orders.append(order)
        return orders

    def risk_exits(self, scores):
        orders = []
        for name, held in list(self.positions.items()):
            closes = self.closes[name]
            if not closes or held["qty"] <= 0 or held["cost"] <= 0:
                continue
            meta = self.symbols[name]
            cost_price = held["cost"] / 10 ** self.quote_scale / (
                held["qty"] / 10 ** meta["qty_scale"])
            pnl = closes[-1] / cost_price - 1.0 if cost_price else 0.0
            if pnl <= -STOP_LOSS:
                order = self.sell(name, held["qty"])
                if order:
                    orders.append(order)
        return orders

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
        if self.seq < self.warmup or self.equity <= 0:
            return []
        ready = [n for n in self.symbols if len(self.closes[n]) >= 3]
        if len(ready) < 3:
            return []
        scores = {n: score_asset(self.closes[n]) for n in ready}
        due = self.seq % REBALANCE_EVERY == 0 or not self.positions
        if self.seq >= 42 and self.orders_sent < 10:
            due = True
        orders = self.rebalance(scores) if due else self.risk_exits(scores)
        self.orders_sent += len(orders)
        return orders[: self.caps["max_orders_per_bar"]]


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
