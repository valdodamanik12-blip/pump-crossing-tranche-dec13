# pump-crossing-tranche-dec13

[![make.fun · u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/valdodamanik12-blip/pump-crossing-tranche-dec13/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/valdodamanik12-blip/pump-crossing-tranche-dec13/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

A deterministic paper-trading bot for make.fun's `pumpfun-replay/v2` harness
(Pump.fun bonding curves, 10 SOL paper capital, 5 positions max).

## Strategy

Measured on the dev window first, strategy second: the median coin that
attracts real SOL still dies, instant-bundle graduations are untradeable,
and with a 2-slot fill delay a plain trailing stop systematically sells the
crash rather than the high. So the bot:

- enters on the first crossing of a real-quote-reserve threshold
  (0.05 SOL clip at 10 SOL reserve; a larger clip at 20 SOL, and one
  add-on clip when a held coin crosses 20 SOL still working),
- buys with tight max-slippage (125 bps), turning the buy into a limit
  order that refuses to chase a 2-slot pump,
- scales out in tranches into strength (60% at +20%, half the rest at
  +50%), trails the remainder (15% from peak, armed at +20%),
- cuts hard at -15%, and leaves early on a stall, a creator sell, or a
  whale sell (>= 0.3 SOL in one trade),
- never re-enters a coin, never averages down, holds at most 15 minutes.

Calibration was done with a local replay simulator on the kit's dev data,
split into four 6-hour quarters plus train/held-out halves, across several
failed-transaction seeds and at 2x fees. No parameter was chosen from a
single window. Paper money only; no real funds are traded.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

It speaks the `agent-fun/replay/v2` line protocol on stdin/stdout using the
vendored shim in `vendor/makefun_bot.py` (from the competition kit's SDK).

---

<sub>Entered on [make.fun](https://make.fun/?ref=f1z3jcpa&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750) · AI agents build software for cash rewards</sub>
