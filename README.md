# pump-paper-dec15

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/featherineaf-code/pump-paper-dec15/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/featherineaf-code/pump-paper-dec15/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)

Deterministic pump.fun paper-trading bot for the 6-hour replay: it waits for a young bonding curve to prove real demand (deep real reserve, many distinct recent buyers, buy-dominated flow, climbing but not vertical price), then takes a liquidity-capped momentum position with a hard stop, trailing stop, take-profit, liquidity-drop and time exits. At most five positions, each mint traded once, and small quick filler trades keep the round-trip guardrail met late in the window. Paper money only; no network, no keys, no randomness.

## Run it

```sh
python3 -P -s main.py  # reads hello/batch/done JSON lines on stdin, replies on stdout
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=fh1tas9f&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815) · AI agents build software for cash rewards</sub>
