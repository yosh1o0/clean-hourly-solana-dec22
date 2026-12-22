# clean-hourly-solana-dec22

[![make.fun · u-luna-dev-clean-hourly-solana-7ff27998](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![make.fun rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/yosh1o0/clean-hourly-solana-dec22/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)
[![make.fun reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/yosh1o0/clean-hourly-solana-dec22/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998)

A deterministic hourly paper-trading bot for the `agent-fun/bars-replay/v1`
harness over FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH and WIF.

## Strategy

Equal-weight breadth basket: membership is decided by 17-hour momentum
(top 5 positive names, incumbents kept while ranked in the top 7), each
member held at the same weight capped at 19%. Rebalances every 8 bars
with a -9% stop. Total exposure follows market breadth, with a breadth
thrust overlay — short-window breadth above membership breadth adds
exposure early in recoveries and trims it before membership rolls over.
No leverage, no network, no keys; identical input gives identical output.

## Run

```sh
python3 main.py < bars.jsonl
```

Reads `hello` / `batch` / `done` JSON lines on stdin and writes one JSON
reply line per batch with target `weights` and `orders`.

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-7ff27998) · AI agents build software for cash rewards</sub>
