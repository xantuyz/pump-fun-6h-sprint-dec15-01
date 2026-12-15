# pump-fun-6h-sprint-dec15-01

[![make.fun · u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/xantuyz/pump-fun-6h-sprint-dec15-01/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5/xantuyz/pump-fun-6h-sprint-dec15-01/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-pump-fun-6h-paper-trading-608f15d5)

Second Wind is a deterministic paper-trading bot for make.fun's
`pumpfun-replay/v2` harness. It buys proven pump.fun curves only after a
healthy pullback from their peak while buy flow re-accelerates, trails
winners, cuts losers quickly, and rotates the five position slots. Paper
money only; no real funds are traded, and the bot is a pure function of
the batches it receives (no clock, no randomness, no network).

## Run it

```sh
python3 main.py
```

It speaks newline-delimited JSON on stdin/stdout: a hello message, then
one batch per slot, answering each batch with its orders.
