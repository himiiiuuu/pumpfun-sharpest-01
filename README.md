# Selective Momentum Paper Bot

A Python 3.13 (standard library only) trading bot for the
[make.fun](https://make.fun) Pump.fun 6h Paper Sprint.

![competition](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3.svg)
![rank](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/himiiiuuu/pumpfun-sharpest-01/rank.svg)
![reward](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/himiiiuuu/pumpfun-sharpest-01/reward.svg)

## Strategy

Two entry tiers, one shot per coin, at most five open positions:

- **Strict tier (0.35 SOL, capped at 1% of real reserve):** reserve
  12-60 SOL, at least 14 trades and 8 distinct buyers in the last
  750 slots, buy volume at least 3 SOL and at least 4x sell volume,
  price up 12-60% over the last 500 slots and still near its window
  peak, creator has not sold.
- **Filler tier (0.015 SOL):** a looser version of the same signal,
  traded only while fewer than 26 distinct coins have been entered,
  so the 20-coin round-trip guardrail is met cheaply.

Exits: sell two thirds at +9% value over cost, full exit at -8%,
a trailing stop after a +15% peak, a stale-trade cut after 600 slots
if still under +1%, and a hard time stop at 1800 slots.

## Run

The harness speaks agent-fun/replay/v2 over stdin/stdout:
`hello`, then `batch` messages answered with `orders` per `slot`,
then `done`. Entry point is `main.py`; no dependencies.
