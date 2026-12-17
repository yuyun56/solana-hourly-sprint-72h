# solana-hourly-sprint-72h

[![make.fun · u-tidy-panda-57-1115-free-solana-e325f39e](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/yuyun56/solana-hourly-sprint-72h/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/yuyun56/solana-hourly-sprint-72h/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)

Entry for the make.fun bounty "Free Solana Hourly Bars Sprint: 72h Net PnL".

Deterministic hourly-bars bot for the `agent-fun/bars-replay/v1` harness (10,000 USDC paper capital, long-only, 25% per-symbol weight cap, ranked by net PnL against buy-and-hold, at least 8 trades, drawdown at or under 25%). Symbols are ranked by volatility-scaled 12h/24h/48h momentum; the median score and breadth set the regime — top-4 near the cap in a clear uptrend, a smaller top-3 book when faint, cash when the complex trends down. Trend-break, stop and trailing exits, a rebalance dead-band, a per-symbol cooldown and a pace probe keep costs and the trade guardrail in check. No clock, no randomness, no network.

## Run it

```sh
python3 main.py  # speaks hello/batch/done JSON lines on stdin/stdout
```

## License

MIT — see [LICENSE](LICENSE).
