# Pump.fun Paper Bot — Early Organic Probe, Profit-Gated Pyramid

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/testheroku000012-hub/pumpfun-paperbot-frey/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/testheroku000012-hub/pumpfun-paperbot-frey/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic, standard-library-only Python bot for make.fun's
[pump.fun 6H paper bot sprint](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
(`agent-fun/replay/v2`, 10 SOL paper capital, ranked by net PnL).

## Strategy

Most bonding-curve coins pump once and die, so size is earned, never assumed:

- **Probe small, early, organic.** A tiny first order (bounded by the
  1%-of-real-reserve cap) only on young coins already showing demand: real
  reserve 1.2–4.5 SOL, net buy flow over the last ~600 slots, at least three
  fresh buyers, price not far below its peak.
- **Pyramid only into confirmed winners.** Adds at +40%, +100% and +220% mark
  return, each gated on flow not reversing and price holding near its peak.
- **Wide trailing exit.** 34% trailing stop from the position peak (normal
  pump.fun noise is 20–30%), a deep disaster stop, partial take-profit at
  +160%, stale-probe rotation, and near-completion positions ride into the
  harness completion close.
- **Guardrail pace keeper.** Tiny short-hold round trips on liquid coins only
  when the distinct-mint round-trip pace falls behind schedule, so the entry
  clears the minimum-activity bar without churning for its own sake.

Parameters were chosen on the published dev window with an offline replay
simulator, favouring configs that stayed guardrail-safe in every 6-hour
sub-window rather than the single best dev score.

## Layout

- `main.py` — the bot (entrypoint, `python3 -P -s main.py`)
- `vendor/makefun_bot.py` — the kit's Python protocol shim, unmodified

No network, no clock, no randomness: decisions are a pure function of the
hello/batch stream, so both graded executions produce identical action logs.
