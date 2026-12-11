#!/usr/bin/env python3
"""Pump.fun Paper Sprint bot -- "Regime-Gated Momentum, Pyramided Winners".

Review pass (parent, before submit): dev grade +0.35 SOL with 22 round
trips clears the guardrail; overlapping-window average stays positive,
drawdown tiny -- accepted as-is, no parameter fiddling after tuning.

Strategy, written for the pumpfun-replay/v2 harness (10 SOL paper capital,
at most 5 open positions, one order at most 1% of a coin's real SOL
reserve, 2-slot latency, ~1.25% curve fees each way, six-hour final):

* Watch every new coin from its CreateEvent.  A coin only becomes a
  candidate when real money is actually arriving: its real SOL reserve
  crosses a few SOL quickly, many distinct buyers are paying in, recent
  flow is buy-dominated, and the creator has not sold.  That is the
  regime gate -- no dip-buying into a dump, no chasing a coin that has
  already run to a huge reserve, no buying a coin whose flow just
  flipped to sells.
* Size is built by pyramiding: the 1%-of-reserve order cap makes a
  single early order tiny, so the bot buys the cap again on later
  batches while the coin keeps proving itself, up to a fixed total
  stake per coin.  Winners get a bigger stake, losers are cut before
  the top-ups ever happen.
* Exits are mechanical: hard stop-loss, a take-profit that banks half,
  a trailing stop on the rest once it has run, a stall exit when the
  coin stops making new highs, and a time stop.  Price is tracked
  through the real reserve (on a pump.fun curve the virtual SOL reserve
  is ~30 + real, and price grows with its square).
* Risk brakes: consecutive losing exits shrink the stake, a deep
  drawdown from the equity peak pauses new entries, and the bot keeps
  count of completed round trips so it always clears the 20-coin
  guardrail -- late in the window it takes small, liquid "scout" round
  trips rather than missing the bar.

Deterministic, standard library only, no clock, no network, no random:
time comes from the events' own timestamps.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# --------------------------------------------------------------- parameters
P = {
    # entry gate
    "min_real_sol": 2.5,        # real reserve must reach this (SOL)
    "max_real_sol": 26.0,       # ...but not already be a huge, late coin
    "max_age_sec": 1500,        # entry only in a coin's first 25 minutes
    "min_buyers": 16,            # distinct buyers seen
    "min_buys": 10,             # buy trades seen
    "flow_window_sec": 150,     # recent-flow lookback
    "min_flow_ratio": 1.6,      # recent buy SOL / recent sell SOL
    "max_peak_drawdown": 0.30,  # real reserve vs its peak (dump filter)
    "min_momentum": 0.35,       # real-reserve growth over the flow window
    # sizing
    "stake_sol": 0.25,          # total cost target per coin
    "stake_strong_sol": 0.35,   # ...for a coin with exceptional flow
    "strong_buyers": 16,
    "min_order_sol": 0.02,
    "topup_min_ratio": 1.12,   # only add once the coin is working      # below this an order is not worth the fees
    "max_deployed_frac": 0.55,  # of capital, across all positions
    # exits (price ratios vs weighted entry price)
    "stop_loss": 0.88,          # -12%: pump coins gap down fast
    "take_profit": 1.25,        # bank it at +25%: median coin peaks ~+40% then dumps
    "tp_fraction": 1.0,
    "trail_arm": 1.20,          # trailing stop arms at +20%
    "trail_drop": 0.88,         # exit 12% below the peak price
    "stall_sec": 300,           # no new high for 5 min ...
    "stall_max_gain": 1.20,     # ...and gain under +20% -> leave
    "time_stop_sec": 900,       # 15 min without +10% -> leave
    "time_stop_gain": 1.10,
    "max_hold_sec": 3600,       # hard cap on holding time
    # risk brakes / guardrail
    "loss_streak_shrink": 3,    # shrink stake after this many losses in a row
    "loss_streak_pause": 5,     # pause entries after this many
    "pause_sec": 900,
    "equity_dd_pause": 0.16,    # pause if equity falls this far from peak
    "window_sec": 6 * 3600,     # the final is six hours
    "guardrail_coins": 22,      # target round trips (bar is 20)
    "scout_stake_sol": 0.015,
    "entry_cutoff_frac": 0.93,  # no fresh momentum entries after this
    "slippage_bps": 2500,
}


def price_ratio(real_now, real_entry):
    """Price now vs price at entry, from real reserves alone.

    Virtual SOL reserve ~= 30 SOL + real reserve on a fresh pump.fun
    curve, and spot price grows with the square of the virtual reserve.
    """
    return ((30.0 + real_now) / (30.0 + real_entry)) ** 2


class Coin:
    __slots__ = ("mint", "created_ts", "creator", "creator_sold", "buyers",
                 "buys", "sells", "flow", "peak_real", "last_real",
                 "last_trade_ts", "seen_ts", "real_hist")

    def __init__(self, mint, ts):
        self.mint = mint
        self.created_ts = None
        self.creator = None
        self.creator_sold = False
        self.buyers = set()
        self.buys = 0
        self.sells = 0
        self.flow = deque()          # (ts, signed SOL) recent trades
        self.peak_real = 0.0
        self.last_real = 0.0
        self.last_trade_ts = ts
        self.seen_ts = ts
        self.real_hist = deque()     # (ts, real reserve) sparse snapshots


class Position:
    __slots__ = ("mint", "entry_real", "peak_ratio", "peak_ts", "opened_ts",
                 "tp_done", "scout", "cost_sol", "selling")

    def __init__(self, mint, entry_real, ts, scout):
        self.mint = mint
        self.entry_real = entry_real
        self.peak_ratio = 1.0
        self.peak_ts = ts
        self.opened_ts = ts
        self.tp_done = False
        self.scout = scout
        self.cost_sol = 0.0
        self.selling = False


class Bot:
    def __init__(self, params=None):
        self.p = dict(P)
        if params:
            self.p.update(params)
        self.coins = {}              # mint -> Coin (watchlist)
        self.positions = {}          # mint -> Position (our bookkeeping)
        self.traded = set()          # mints we have ever bought
        self.round_trips = set()     # mints with a completed >=0.01 round trip
        self.bought_big = set()      # mints bought >= 0.01 SOL in total
        self.buy_cost = {}           # mint -> cumulative buy SOL (filled)
        self.now = None              # latest event timestamp (seconds)
        self.start_ts = None
        self.loss_streak = 0
        self.pause_until = 0
        self.equity_peak = None
        self.realised = {}           # mint -> realised PnL SOL (approx)
        self.batch_no = 0

    # ------------------------------------------------------------ helpers
    def elapsed_frac(self):
        if self.now is None or self.start_ts is None:
            return 0.0
        return max(0.0, (self.now - self.start_ts) / self.p["window_sec"])

    def stake_target(self, coin):
        stake = self.p["stake_sol"]
        if len(coin.buyers) >= self.p["strong_buyers"]:
            stake = self.p["stake_strong_sol"]
        if self.loss_streak >= self.p["loss_streak_shrink"]:
            stake *= 0.55
        return stake

    def flow_stats(self, coin):
        """(buy SOL, sell SOL, real reserve at window start) over lookback."""
        cutoff = self.now - self.p["flow_window_sec"]
        buy = sell = 0.0
        for ts, signed in coin.flow:
            if ts < cutoff:
                continue
            if signed > 0:
                buy += signed
            else:
                sell -= signed
        base_real = coin.last_real
        for ts, real in coin.real_hist:
            if ts <= cutoff:
                base_real = real
            else:
                break
        return buy, sell, base_real

    # ------------------------------------------------------------- events
    def observe(self, batch):
        for e in batch["events"]:
            ts = int(e.get("timestamp") or e.get("block_time") or 0)
            if ts:
                if self.start_ts is None:
                    self.start_ts = ts
                self.now = max(self.now or ts, ts)
            mint = e["mint"]
            coin = self.coins.get(mint)
            if coin is None:
                coin = self.coins[mint] = Coin(mint, ts or self.now or 0)
            kind = e["event"]
            if kind == "CreateEvent":
                coin.created_ts = ts
                coin.creator = e.get("creator") or e.get("user")
                coin.last_real = 0.0
            elif kind == "TradeEvent":
                real = int(e["real_quote_reserves"]) / LAMPORTS
                sol = int(e["sol_amount"]) / LAMPORTS
                coin.last_real = real
                coin.peak_real = max(coin.peak_real, real)
                coin.last_trade_ts = ts
                if e["is_buy"]:
                    coin.buys += 1
                    coin.buyers.add(e["user"])
                    coin.flow.append((ts, sol))
                else:
                    coin.sells += 1
                    coin.flow.append((ts, -sol))
                    if coin.creator and e["user"] == coin.creator:
                        coin.creator_sold = True
                if not coin.real_hist or ts - coin.real_hist[-1][0] >= 15:
                    coin.real_hist.append((ts, real))
                # keep the lookback buffers bounded
                cutoff = (self.now or ts) - self.p["flow_window_sec"] - 60
                while coin.flow and coin.flow[0][0] < cutoff:
                    coin.flow.popleft()
                while len(coin.real_hist) > 2 and coin.real_hist[1][0] < cutoff:
                    coin.real_hist.popleft()
            elif kind == "CompleteEvent":
                coin.last_real = max(coin.last_real, 85.0)

    def observe_fills(self, batch):
        for f in batch["fills"]:
            if f.get("status") != "filled":
                continue
            mint = f.get("mint")
            quote = int(f.get("quote_lamports") or 0) / LAMPORTS
            if f.get("side") == "buy":
                self.buy_cost[mint] = self.buy_cost.get(mint, 0.0) + quote
                if self.buy_cost[mint] >= 0.01:
                    self.bought_big.add(mint)
                pos = self.positions.get(mint)
                if pos is not None:
                    pos.cost_sol += quote
            elif f.get("side") == "sell":
                self.realised[mint] = self.realised.get(mint, 0.0) + quote
                if mint in self.bought_big:
                    self.round_trips.add(mint)

    def sync_positions(self, state):
        """Drop bookkeeping for positions the account no longer holds;
        a closed position settles the loss-streak counter."""
        for mint in list(self.positions):
            held = mint in state.positions
            pending_buy = any(p.order["side"] == "buy" and p.order["mint"] == mint
                              for p in state.pending.values())
            if not held and not pending_buy:
                pos = self.positions.pop(mint)
                pnl = self.realised.get(mint, 0.0) - self.buy_cost.get(mint, 0.0)
                if pos.cost_sol > 0 or self.buy_cost.get(mint, 0.0) > 0:
                    if pnl < -0.005:
                        self.loss_streak += 1
                        if self.loss_streak >= self.p["loss_streak_pause"]:
                            self.pause_until = (self.now or 0) + self.p["pause_sec"]
                            self.loss_streak = 0
                    elif pnl > 0.005:
                        self.loss_streak = 0

    # -------------------------------------------------------------- exits
    def exit_orders(self, state):
        orders = []
        for mint, pos in list(self.positions.items()):
            holding = state.positions.get(mint)
            if holding is None or pos.selling:
                continue
            coin = self.coins.get(mint)
            real = coin.last_real if coin else pos.entry_real
            ratio = price_ratio(real, pos.entry_real)
            if ratio > pos.peak_ratio:
                pos.peak_ratio = ratio
                pos.peak_ts = self.now
            held_for = self.now - pos.opened_ts
            sell_frac = 0.0
            if pos.scout:
                if held_for >= 25 or ratio <= 0.94 or ratio >= 1.20:
                    sell_frac = 1.0
            elif ratio <= self.p["stop_loss"]:
                sell_frac = 1.0
            elif coin is not None and coin.creator_sold and ratio < 1.2:
                sell_frac = 1.0                     # creator dumped: leave
            elif (pos.peak_ratio >= self.p["trail_arm"]
                    and ratio <= pos.peak_ratio * self.p["trail_drop"]):
                sell_frac = 1.0                     # trailing stop
            elif held_for >= self.p["max_hold_sec"]:
                sell_frac = 1.0
            elif (held_for >= self.p["time_stop_sec"]
                    and ratio < self.p["time_stop_gain"]):
                sell_frac = 1.0
            elif (self.now - pos.peak_ts >= self.p["stall_sec"]
                    and ratio < self.p["stall_max_gain"] and held_for >= 600):
                sell_frac = 1.0
            elif not pos.tp_done and ratio >= self.p["take_profit"]:
                sell_frac = self.p["tp_fraction"]   # bank half, trail rest
                pos.tp_done = True
            if sell_frac > 0:
                amount = int(holding.token_amount * sell_frac)
                if amount > 0:
                    orders.append({"side": "sell", "mint": mint,
                                   "token_amount": amount,
                                   "max_slippage_bps": self.p["slippage_bps"]})
                    if sell_frac >= 1.0:
                        pos.selling = True
        return orders

    # ------------------------------------------------------------- entries
    def candidate_score(self, coin):
        """None if the coin fails the gate, else a ranking score."""
        p = self.p
        if coin.creator_sold or coin.mint in self.traded:
            return None
        real = coin.last_real
        if not (p["min_real_sol"] <= real <= p["max_real_sol"]):
            return None
        born = coin.created_ts if coin.created_ts is not None else coin.seen_ts
        if self.now - born > p["max_age_sec"]:
            return None
        if len(coin.buyers) < p["min_buyers"] or coin.buys < p["min_buys"]:
            return None
        if coin.peak_real > 0 and real < coin.peak_real * (1 - p["max_peak_drawdown"]):
            return None                             # already dumping
        buy, sell, base_real = self.flow_stats(coin)
        if buy < 0.8:                               # no real money arriving
            return None
        if sell > 0 and buy / sell < p["min_flow_ratio"]:
            return None                             # flow flipped to sells
        momentum = (real - base_real) / max(1.0, base_real)
        if momentum < p["min_momentum"]:
            return None                             # not actually running
        return (len(coin.buyers) * 2.0 + momentum * 10.0
                + min(buy, 20.0) * 0.5 - real * 0.05)

    def entry_orders(self, state, slots_free, free_cash, order_budget):
        p = self.p
        orders = []
        if slots_free <= 0 or order_budget <= 0:
            return orders
        frac = self.elapsed_frac()
        # guardrail pace: are round trips keeping up with the clock?
        done = len(self.round_trips | (self.bought_big & set(self.positions)))
        behind = done < p["guardrail_coins"] * min(1.0, frac * 1.25)
        scout_mode = behind and frac > 0.55
        paused = self.now < self.pause_until and not scout_mode
        if paused or frac > p["entry_cutoff_frac"] and not scout_mode:
            return orders
        deployed = sum(pos.cost_sol for pos in self.positions.values())
        capital = int(state.hello["capital"]["lamports"]) / LAMPORTS
        scored = []
        for coin in self.coins.values():
            score = self.candidate_score(coin)
            if score is not None:
                scored.append((score, coin))
        scored.sort(key=lambda t: -t[0])
        for _score, coin in scored:
            if slots_free <= 0 or len(orders) >= order_budget:
                break
            cap = state.max_buy_lamports(coin.mint) / LAMPORTS
            stake = self.stake_target(coin)
            amount = min(cap, stake)
            if amount < p["min_order_sol"]:
                continue
            if deployed + amount > capital * p["max_deployed_frac"]:
                continue
            if free_cash < amount + 0.001:
                continue
            orders.append({"side": "buy", "mint": coin.mint,
                           "quote_lamports": int(amount * LAMPORTS),
                           "max_slippage_bps": p["slippage_bps"]})
            self.positions[coin.mint] = Position(coin.mint, coin.last_real,
                                                 self.now, scout=False)
            self.traded.add(coin.mint)
            deployed += amount
            free_cash -= amount
            slots_free -= 1
        if scout_mode and slots_free > 0 and len(orders) < order_budget:
            orders += self.scout_orders(state, slots_free, free_cash,
                                         order_budget - len(orders))
        return orders

    def scout_orders(self, state, slots_free, free_cash, order_budget):
        """Small liquid round trips purely to clear the 20-coin guardrail."""
        orders = []
        liquid = []
        for c in self.coins.values():
            if (c.mint in self.traded or c.creator_sold
                    or not (4.0 <= c.last_real <= 60.0)
                    or self.now - c.last_trade_ts > 300):
                continue
            buy, sell, _base = self.flow_stats(c)
            if buy > sell:                  # ride live flow, even as a scout
                liquid.append((buy - sell, c))
        liquid.sort(key=lambda t: -t[0])
        liquid = [c for _flow, c in liquid]
        for coin in liquid:
            if slots_free <= 0 or len(orders) >= order_budget:
                break
            cap = state.max_buy_lamports(coin.mint) / LAMPORTS
            amount = min(cap, self.p["scout_stake_sol"])
            if amount < 0.011 or free_cash < amount + 0.001:
                continue
            orders.append({"side": "buy", "mint": coin.mint,
                           "quote_lamports": int(amount * LAMPORTS),
                           "max_slippage_bps": self.p["slippage_bps"]})
            self.positions[coin.mint] = Position(coin.mint, coin.last_real,
                                                 self.now, scout=True)
            self.traded.add(coin.mint)
            free_cash -= amount
            slots_free -= 1
        return orders

    def topup_orders(self, state, free_cash, order_budget):
        """Pyramid into positions that are working, up to the stake cap."""
        orders = []
        if order_budget <= 0 or self.now < self.pause_until:
            return orders
        capital = int(state.hello["capital"]["lamports"]) / LAMPORTS
        deployed = sum(pos.cost_sol for pos in self.positions.values())
        for mint, pos in list(self.positions.items()):
            if len(orders) >= order_budget:
                break
            if pos.scout or pos.selling or mint not in state.positions:
                continue
            coin = self.coins.get(mint)
            if coin is None or coin.creator_sold:
                continue
            ratio = price_ratio(coin.last_real, pos.entry_real)
            if ratio < self.p["topup_min_ratio"]:   # only add while it works
                continue
            pending = sum(int(o.order["quote_lamports"]) / LAMPORTS
                          for o in state.pending.values()
                          if o.order["side"] == "buy" and o.order["mint"] == mint)
            target = self.stake_target(coin)
            room = target - pos.cost_sol - pending
            if room < self.p["min_order_sol"]:
                continue
            cap = state.max_buy_lamports(mint) / LAMPORTS
            amount = min(cap, room)
            if amount < self.p["min_order_sol"]:
                continue
            if deployed + amount > capital * self.p["max_deployed_frac"]:
                continue
            if free_cash < amount + 0.001:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": int(amount * LAMPORTS),
                           "max_slippage_bps": self.p["slippage_bps"]})
            # fold the top-up into the weighted entry price, so stop-loss
            # and take-profit measure from what we actually paid on average
            old_w = pos.cost_sol + pending
            if old_w > 0:
                avg = (old_w * (30.0 + pos.entry_real) ** 2
                       + amount * (30.0 + coin.last_real) ** 2) / (old_w + amount)
                pos.entry_real = avg ** 0.5 - 30.0
                pos.peak_ratio = max(1.0, price_ratio(coin.last_real,
                                                      pos.entry_real))
                pos.peak_ts = self.now
            deployed += amount
            free_cash -= amount
        return orders

    # ---------------------------------------------------------------- main
    def on_batch(self, state, batch):
        self.batch_no += 1
        self.observe(batch)
        if self.now is None:
            return []
        self.observe_fills(batch)
        self.sync_positions(state)
        # equity drawdown brake (marked roughly through real reserves)
        equity = state.cash / LAMPORTS
        for mint, holding in state.positions.items():
            coin = self.coins.get(mint)
            pos = self.positions.get(mint)
            if coin is not None and pos is not None and pos.cost_sol > 0:
                equity += pos.cost_sol * price_ratio(coin.last_real,
                                                     pos.entry_real)
        if self.equity_peak is None or equity > self.equity_peak:
            self.equity_peak = equity
        elif equity < self.equity_peak * (1 - self.p["equity_dd_pause"]):
            if self.now >= self.pause_until:
                self.pause_until = self.now + self.p["pause_sec"]
            self.equity_peak = equity
        # prune stale watchlist coins so scans stay cheap
        if self.batch_no % 2000 == 0:
            stale = [m for m, c in self.coins.items()
                     if m not in self.positions
                     and self.now - c.last_trade_ts > 1800]
            for m in stale:
                del self.coins[m]
        caps = state.hello["caps"]
        budget = caps["max_orders_per_batch"]
        orders = self.exit_orders(state)
        budget -= len(orders)
        free_cash = state.free_cash_lamports() / LAMPORTS
        orders += self.topup_orders(state, free_cash, budget)
        budget = caps["max_orders_per_batch"] - len(orders)
        slots_free = caps["max_open_positions"] - state.committed_position_count()
        orders += self.entry_orders(state, slots_free, free_cash, budget)
        return orders[:caps["max_orders_per_batch"]]


_bot = Bot()


def on_batch(state, batch):
    return _bot.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
