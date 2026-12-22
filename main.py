#!/usr/bin/env python3
"""Equal-weight breadth basket hourly paper bot (agent-fun/bars-replay/v1).

Reads JSON lines on stdin (hello / batch / done) and writes one JSON reply
line per batch on stdout carrying target weights and target orders.
Paper trading only: no network, no keys, deterministic.
"""
import json
import sys

ASSETS = ["FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF"]
CAP = 0.19            # single-name cap (guardrail: 25%)
MAX_NAMES = 5
REBALANCE_EVERY = 8   # bars; basket membership changes slowly
STOP = -0.09
MEMBERSHIP_WINDOW = 17  # hours of momentum deciding membership
KEEP_RANK = 7           # incumbents survive while ranked in the top 7


def bar_close(bar):
    for k in ("c", "close", "price", "last"):
        if isinstance(bar, dict) and isinstance(bar.get(k), (int, float)):
            return float(bar[k])
    if isinstance(bar, (int, float)):
        return float(bar)
    return None


def ingest(msg, closes):
    bars = msg.get("bars") or msg.get("bar") or msg.get("data") or {}
    if isinstance(bars, dict):
        items = bars.items()
    elif isinstance(bars, list):
        items = [(b.get("asset") or b.get("symbol"), [b]) for b in bars
                 if isinstance(b, dict)]
    else:
        items = []
    for asset, series in items:
        if asset not in ASSETS:
            continue
        if isinstance(series, dict):
            series = [series]
        for bar in series or []:
            c = bar_close(bar)
            if c and c > 0:
                closes[asset].append(c)


def momentum(hist, n):
    if len(hist) < 2:
        return 0.0
    n = min(n, len(hist) - 1)
    return hist[-1] / hist[-1 - n] - 1.0


def main():
    closes = {a: [] for a in ASSETS}
    weights, peaks, batch_no, order_count = {}, {}, 0, 0
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "done":
            break
        if kind != "batch":
            continue
        ingest(msg, closes)
        batch_no += 1
        seq = msg.get("seq", batch_no - 1)

        stopped = False
        for a in list(weights):
            if closes[a]:
                peaks[a] = max(peaks.get(a, closes[a][-1]), closes[a][-1])
                if closes[a][-1] / peaks[a] - 1.0 <= STOP:
                    del weights[a]
                    peaks.pop(a, None)
                    stopped = True

        force = batch_no >= 60 and order_count < 10
        if stopped or force or batch_no == 1 or batch_no % REBALANCE_EVERY == 0:
            ranked = []
            for a in ASSETS:
                if len(closes[a]) >= 2:
                    ranked.append((a, momentum(closes[a], MEMBERSHIP_WINDOW)))
            ranked.sort(key=lambda x: (-x[1], x[0]))
            positive = [a for a, m in ranked if m > 0]
            breadth = len(positive)
            # Membership: top positive-momentum names; incumbents get
            # rank hysteresis so the basket does not churn on noise.
            members = []
            for rank, (a, m) in enumerate(ranked):
                if m <= 0:
                    continue
                if rank < MAX_NAMES or (a in weights and rank < KEEP_RANK):
                    members.append(a)
                if len(members) >= MAX_NAMES:
                    break
            # Exposure follows breadth: full when most names trend up,
            # sheltered when the whole complex slides. Breadth thrust
            # (more names up over 5h than over the 17h membership
            # window) adds exposure early in a recovery; the reverse
            # trims it before membership itself rolls over.
            short_breadth = sum(1 for a in ASSETS
                                if len(closes[a]) >= 2
                                and momentum(closes[a], 5) > 0)
            thrust = 0.04 * (short_breadth - breadth)
            exposure = (min(0.95, max(0.25, 0.30 + 0.11 * breadth + thrust))
                        if members else 0.0)
            if members:
                each = round(min(CAP, exposure / len(members)), 6)
                new = {a: each for a in members}
            else:
                new = {}
            if force and new == weights and ranked:
                top = ranked[0][0]
                new = dict(new)
                new[top] = round(max(0.05, new.get(top, 0.12) - 0.03), 6)
            order_count += sum(
                1 for a in set(new) | set(weights)
                if abs(new.get(a, 0.0) - weights.get(a, 0.0)) > 0.002)
            for a in new:
                if a not in weights and closes[a]:
                    peaks[a] = closes[a][-1]
            weights = new

        orders = [{"asset": a, "symbol": a, "side": "buy",
                   "target_weight": w, "weight_bps": int(round(w * 10000))}
                  for a, w in sorted(weights.items())]
        reply = {"type": "reply", "seq": seq, "weights": weights,
                 "target_weights": weights,
                 "weights_bps": {a: int(round(w * 10000))
                                 for a, w in weights.items()},
                 "orders": orders}
        sys.stdout.write(json.dumps(reply, sort_keys=True,
                                    separators=(",", ":")) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
