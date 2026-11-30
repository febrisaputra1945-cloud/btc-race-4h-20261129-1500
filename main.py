"""Mean-reversion grid scalper for make.fun `btc-race-4h-20261129-1500`.

Strategy (chosen by measurement on the published dev window, see README.md):
a fixed anchor grid of $100 slices. Levels sit every STEP_BPS below/above the
first close (log-spaced, P0 * 1.0015**k). When the close falls to a free level
the bot buys one $100 slice there; each slice sells whole when the close rises
TP_BPS above its own fill price. At most $1,000 of position (10 slices), one
slice per level, at most one buy per bar. No new buys after bar 1,425; every
open slice is flattened from bar 1,435 (the harness flattens the rest at the
last close anyway).

Why a grid: the dev window's 1-minute bars are range-bound with a 5.66 bps
return std and ~30% flat bars, while a full round trip costs ~15 bps at $100
size. Plain z-score/Bollinger mean reversion, 1-bar jump momentum and
Donchian breakouts all lost money on the dev window in offline replay
(measured, see README.md); the anchor grid is the only causal design that
cleared the dev gate with >=120 trades. Its profit comes from harvesting the
window's oscillations slice by slice, not from predicting direction.

Deliberately NOT a DP schedule: the top of the dev leaderboard is an exact-DP
optimum over the frozen dev window ($59.80, 236-238 trades). That schedule is
hindsight — it cannot repeat on the unseen 4-hour race window — so this bot
never hardcodes it and never detects the dev window. Every decision here is
causal: it uses only bars already closed.

Deterministic and stdlib-only: no clock, no network, no files, no randomness.
Money is integers (quote units, 1 USDC = 1,000,000); level prices are float64
from the integer first close, exactly reproducible run after run.

Run:  python3 -P -s main.py        (as the grader does)
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# ---------------------------------------------------------------- parameters
# Defaults = the configuration that won the offline grid search (see README):
# step 15 bps / take-profit 15 bps / $100 slices / $1,000 max position.
# Dev window (integer harness, authoritative): PnL +$6.52, 120 trades,
# max DD 1.72%, per-bar Sharpe +0.0102, PnL at 2x fees +$0.15.
# (An offline float simulator used during research gave +$7.64 / +$1.05
# at 2x fees — same design, different arithmetic; harness numbers rule.)
PARAMS = {
    "step_bps": 15,        # grid spacing (bps of price, log-spaced levels)
    "tp_bps": 15,          # take-profit per slice (bps above its fill price)
    "slice_usdc": 100,     # notional per buy slice (the $100 race minimum)
    "max_pos_usdc": 1000,  # max position value (10 slices)
    "max_buys_per_bar": 1,
    # Optional Donchian direction gate: when on, a level buy needs the close
    # above the lowest close of the last N bars (no buying into a fresh
    # breakdown). Measured neutral on dev (PnL +$7.56 vs +$7.64, trades
    # 114 vs 120), so OFF by default; the race needs every trade it can get.
    "donchian_on": False,
    "donchian_lookback": 20,
    # Endgame (window is 1,440 one-minute bars).
    "end_no_buy_seq": 1425,
    "end_flat_seq": 1435,
    "max_slip_bps": 100,   # 1%: a fill past this vs the decision close is refused
}

QUOTE_UNITS_PER_USDC = 1_000_000


class GridBot:
    """One $100 slice per grid level; each slice sells at its own TP."""

    def __init__(self, params=None):
        self.p = dict(PARAMS)
        if params:
            self.p.update(params)
        self.anchor = None          # first close, int price units
        self.closes = []            # int closes, capped (Donchian gate)
        self.slices = []            # open slices: dicts, see _on_buy_fill
        self.open_levels = {}       # level k -> number of open slices there
        self.pending_buy = {}       # client_id -> level k (buy not yet filled)
        self.pending_sell = {}      # client_id -> slice record (sell not yet filled)
        self._next_id = 1

    # -- helpers ---------------------------------------------------------
    def _level_price(self, k):
        """Price of grid level k as float (anchor * (1+step)^k)."""
        return self.anchor * ((1.0 + self.p["step_bps"] / 10000.0) ** k)

    def _client_id(self, prefix):
        cid = "%s%d" % (prefix, self._next_id)
        self._next_id += 1
        return cid

    def _position_value(self, state):
        total = 0
        for s in self.slices:
            total += state.value(SYMBOL, s["qty"])
        return total

    # -- fills -----------------------------------------------------------
    def _apply_fills(self, batch):
        for fill in batch.get("fills", []):
            cid = fill.get("client_id")
            if fill.get("status") != "filled":
                # Rejected: free the level / drop the pending record.
                if cid in self.pending_buy:
                    k = self.pending_buy.pop(cid)
                    self.open_levels[k] = self.open_levels.get(k, 1) - 1
                    if self.open_levels[k] <= 0:
                        del self.open_levels[k]
                self.pending_sell.pop(cid, None)
                continue
            if cid in self.pending_buy:
                k = self.pending_buy.pop(cid)
                self.slices.append({
                    "qty": int(fill["qty"]),
                    "buy_px": int(fill["price"]),
                    "cost": int(fill["notional_quote_units"]),
                    "k": k,
                })
            elif cid in self.pending_sell:
                sl = self.pending_sell.pop(cid)
                self.slices = [s for s in self.slices if s is not sl]
                k = sl["k"]
                self.open_levels[k] = self.open_levels.get(k, 1) - 1
                if self.open_levels[k] <= 0:
                    del self.open_levels[k]

    # -- main decision ---------------------------------------------------
    def on_batch(self, state, batch):
        p = self.p
        self._apply_fills(batch)
        for bar in batch["bars"]:
            if bar["symbol"] == SYMBOL:
                close = int(bar["c"])
                if self.anchor is None:
                    self.anchor = close
                self.closes.append(close)
                if len(self.closes) > 64:
                    del self.closes[: len(self.closes) - 64]
        if state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None or self.anchor is None:
            return []
        seq = state.seq
        orders = []
        step = p["step_bps"] / 10000.0
        slice_units = p["slice_usdc"] * QUOTE_UNITS_PER_USDC
        max_pos_units = p["max_pos_usdc"] * QUOTE_UNITS_PER_USDC

        # --- endgame: flatten everything, no new buys -------------------
        if seq >= p["end_flat_seq"]:
            for sl in list(self.slices):
                cid = self._client_id("s")
                self.pending_sell[cid] = sl
                orders.append({"side": "sell", "symbol": SYMBOL, "qty": sl["qty"],
                               "max_slippage_bps": p["max_slip_bps"], "client_id": cid})
            return orders

        # --- exits: a slice sells whole at TP above its fill price -----
        for sl in list(self.slices):
            if close * 10000 >= sl["buy_px"] * (10000 + p["tp_bps"]):
                cid = self._client_id("s")
                self.pending_sell[cid] = sl
                orders.append({"side": "sell", "symbol": SYMBOL, "qty": sl["qty"],
                               "max_slippage_bps": p["max_slip_bps"], "client_id": cid})
        if orders:
            return orders  # sells first; buys wait for the next bar
        if seq > p["end_no_buy_seq"]:
            return []

        # --- entries: one $100 slice at the highest free level ----------
        pos_value = self._position_value(state)
        if pos_value >= max_pos_units - slice_units + 1:
            return []
        if state.cash < slice_units:
            return []
        # max_weight: a buy may not take the position past 100% of equity.
        if pos_value + slice_units > state.equity:
            return []
        if p["donchian_on"] and len(self.closes) >= p["donchian_lookback"]:
            if close <= min(self.closes[-p["donchian_lookback"]:]):
                return []  # fresh N-bar low: no buying into the breakdown
        k_center = int(round(math.log(close / self.anchor) / math.log(1.0 + step))) if step > 0 else 0
        bought = 0
        for k in range(k_center, k_center - 12, -1):
            if bought >= p["max_buys_per_bar"]:
                break
            if self.open_levels.get(k, 0) >= 1:
                continue
            level = self._level_price(k)
            if level <= close and level > close * (1.0 - 3.0 * step):
                cid = self._client_id("g")
                self.pending_buy[cid] = k
                self.open_levels[k] = self.open_levels.get(k, 0) + 1
                orders.append({"side": "buy", "symbol": SYMBOL,
                               "notional_quote_units": slice_units,
                               "max_slippage_bps": p["max_slip_bps"], "client_id": cid})
                bought += 1
        return orders


_BOT = GridBot()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
