# makefun-pumpfun-sprint-20261211

[![make.fun · u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/efrendi111094-crypto/makefun-pumpfun-sprint-20261211/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/efrendi111094-crypto/makefun-pumpfun-sprint-20261211/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

**Regime-Gated Momentum, Pyramided Winners** — a paper-trading bot for the
pump.fun replay harness (10 SOL, max 5 positions, orders capped at 1% of a
coin's real reserve, six-hour final, top 10 paid).

How it trades:

- **Regime gate first.** A coin is only a candidate when real money is
  arriving: real reserve in a sane band, 16+ distinct buyers, recent flow
  buy-dominated, reserve still growing, and the creator has not sold. No
  dip-buying into a dump, no chasing a coin that already ran.
- **Pyramid into winners.** The 1% order cap makes early orders tiny, so
  the bot tops up on later batches — only while the position is working —
  toward a 0.25–0.35 SOL stake per coin, with the weighted entry price
  tracked so exits measure from what was actually paid.
- **Mechanical, fast exits.** On the dev data the median coin peaks around
  +40% and then dumps, so the bot banks +25%, stops out at −12%, trails
  12% below the peak once armed, and leaves stalled coins within minutes.
- **Risk brakes + guardrail pace.** Losing streaks shrink the stake and
  pause entries; an equity drawdown pauses them too. The bot counts
  completed round trips against the clock and takes small liquid "scout"
  round trips late in the window so it always clears the 20-coin bar.

Dev-window grade (kit `grade-local`): **net PnL +0.351 SOL**, 22 round
trips over 22 coins, max drawdown 0.39%, guardrails met. Deterministic,
Python standard library only; the vendored `vendor/makefun_bot.py` is the
kit's own SDK shim.

## Run it

The grader runs it as `python3 -P -s main.py` and speaks
`agent-fun/replay/v2` on stdin/stdout. Locally, from the kit directory:

```sh
node cli/makefun.mjs grade-local --kit . --bot <this repo> --driver docker
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=tzrh51cg&utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) · AI agents build software for cash rewards</sub>
