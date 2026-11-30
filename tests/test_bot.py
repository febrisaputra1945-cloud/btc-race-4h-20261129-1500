"""Unit tests for the btc-race-4h grid scalper (main.py).

Run from the entry directory:  python3 -m unittest discover -s tests -v
Standard library only. The strategy is exercised through the vendored SDK's
BarsState (as its docstring suggests), plus one subprocess protocol test.
"""
import hashlib
import json
import math
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "vendor"))
sys.path.insert(0, ROOT)

import makefun_bars
from main import GridBot, PARAMS, SYMBOL, QUOTE_UNITS_PER_USDC

# $59,000.00 in price units (price_scale 5).
P0 = 5_900_000_000
USDC100 = 100 * QUOTE_UNITS_PER_USDC


def hello():
    return {
        "type": "hello", "protocol": "agent-fun/bars-replay/v1", "seed": "1",
        "symbols": [{"symbol": SYMBOL, "mint": "cbbtcf3aa214zXHbiAZQwf4122FBYbraNdFqgw4iMij",
                     "price_scale": 5, "qty_scale": 8}],
        "capital": {"quote": "USDC", "quote_scale": 6, "quote_units": "1000000000"},
        "bar_interval": "1m", "first_close_ms": 1795878060000,
        "caps": {"max_open_positions": 1, "max_orders_per_bar": 16,
                 "max_weight_bps": 10000, "shorts": False, "leverage": False},
        "fees": {"fee_bps": 4, "slippage_bps": 2, "min_notional_quote_units": "100000000"},
        "latency_bars": 1,
    }


def bar(close, t=1795878060000):
    return {"symbol": SYMBOL, "t": t, "o": str(close), "h": str(close),
            "l": str(close), "c": str(close), "v": None,
            "o_depth": ["633366933095"], "c_depth": ["633366933095"]}


def batch(seq, close, fills=None, cash=1_000_000_000, positions=None, qty_cost=None):
    """A batch whose account the test controls outright."""
    pos = []
    if positions:
        for qty, cost in positions:
            pos.append({"symbol": SYMBOL, "qty": str(qty), "cost_quote_units": str(cost)})
    equity = cash + sum(q * close * 10 ** 6 // 10 ** 13 for q, _ in (positions or []))
    return {"type": "batch", "seq": seq, "t": 1795878060000 + seq * 60000,
            "bars": [bar(close)], "fills": fills or [],
            "account": {"cash_quote_units": str(cash), "positions": pos,
                        "equity_quote_units": str(equity)}}


def drive(bot, closes, fills_per_bar=None, cash_fn=None):
    """Feed closes to a fresh bot; returns the list of order-lists per bar."""
    state = makefun_bars.BarsState(hello())
    out = []
    cash = 1_000_000_000
    positions = []
    for seq, close in enumerate(closes):
        fills = (fills_per_bar or {}).get(seq, [])
        # The account the harness would report: cash falls by buy notionals,
        # positions appear after buy fills. Tests that need fills simulate
        # them explicitly via fills_per_bar and cash_fn.
        if cash_fn is not None:
            cash, positions = cash_fn(seq, fills, cash, positions)
        b = batch(seq, close, fills=fills, cash=cash, positions=positions)
        state.apply_batch(b)
        out.append(bot.on_batch(state, b))
    return out


def fill_buy(cid, qty, price, notional):
    return {"client_id": cid, "symbol": SYMBOL, "side": "buy", "status": "filled",
            "reason": None, "decided_bar": 0, "fill_bar": 0, "price": str(price),
            "qty": str(qty), "notional_quote_units": str(notional),
            "fee_quote_units": "40000"}


def fill_sell(cid, qty, price, proceeds):
    return {"client_id": cid, "symbol": SYMBOL, "side": "sell", "status": "filled",
            "reason": None, "decided_bar": 0, "fill_bar": 0, "price": str(price),
            "qty": str(qty), "notional_quote_units": str(proceeds),
            "fee_quote_units": "40000"}


def reject(cid, side, reason="max_slippage"):
    return {"client_id": cid, "symbol": SYMBOL, "side": side, "status": "rejected",
            "reason": reason, "decided_bar": 0, "fill_bar": 0, "price": "0",
            "qty": "0", "notional_quote_units": "0", "fee_quote_units": "0"}


class TestBasics(unittest.TestCase):
    def test_hello_state(self):
        s = makefun_bars.BarsState(hello())
        self.assertEqual(s.cash, 1_000_000_000)
        self.assertEqual(s.equity, 1_000_000_000)
        self.assertEqual(s.close(SYMBOL), None)

    def test_first_bar_buys_anchor_level(self):
        bot = GridBot()
        out = drive(bot, [P0])
        self.assertEqual(len(out[0]), 1)
        o = out[0][0]
        self.assertEqual(o["side"], "buy")
        self.assertEqual(o["symbol"], SYMBOL)
        self.assertEqual(int(o["notional_quote_units"]), USDC100)
        self.assertEqual(o["max_slippage_bps"], 100)

    def test_buy_notional_is_exactly_100_usdc(self):
        bot = GridBot()
        out = drive(bot, [P0, P0, P0])
        for orders in out:
            for o in orders:
                if o["side"] == "buy":
                    self.assertEqual(int(o["notional_quote_units"]), 100_000_000)

    def test_no_second_buy_same_level(self):
        # Flat price: the grid walks down levels 0,-1,-2,-3 (all within
        # 3 steps of the close) and then stops; no level is ever bought twice.
        bot = GridBot()
        out = drive(bot, [P0] * 10)
        self.assertTrue(all(v <= 1 for v in bot.open_levels.values()))
        buys = [o for orders in out for o in orders if o["side"] == "buy"]
        self.assertEqual(len(buys), 4)
        self.assertEqual(len({o["client_id"] for o in buys}), 4)

    def test_buy_lower_level_after_drop(self):
        # Drop 30 bps (two levels): the bot buys the lower level too.
        bot = GridBot()
        drop = int(P0 * (1 - 0.0030))
        out = drive(bot, [P0, drop])
        buys = [o for orders in out for o in orders if o["side"] == "buy"]
        self.assertEqual(len(buys), 2)

    def test_rising_price_buys_distinct_levels(self):
        bot = GridBot()
        up = int(P0 * (1 + 0.0030))
        drive(bot, [P0, up, up, up, up])
        self.assertTrue(all(v <= 1 for v in bot.open_levels.values()))

    def test_max_orders_per_reply(self):
        bot = GridBot()
        out = drive(bot, [P0] * 50)
        for orders in out:
            self.assertLessEqual(len(orders), 16)


class TestSlicesAndFills(unittest.TestCase):
    def _bot_with_slice(self, buy_px=None):
        """Build a bot holding one slice via a real buy fill.

        The fill is applied directly (not through on_batch) so no extra
        grid buys pollute the scenario.
        """
        bot = GridBot()
        state = makefun_bars.BarsState(hello())
        b0 = batch(0, P0)
        state.apply_batch(b0)
        orders = bot.on_batch(state, b0)
        self.assertEqual(len(orders), 1)
        cid = orders[0]["client_id"]
        px = buy_px if buy_px is not None else P0
        qty = 100_000_000 * 9996 // 10000 * 10 ** 13 // (px * 10 ** 6)
        f = fill_buy(cid, qty, px, 100_000_000)
        b1 = batch(1, P0, fills=[f], cash=900_000_000, positions=[(qty, 100_000_000)])
        state.apply_batch(b1)
        bot._apply_fills(b1)
        self.assertEqual(len(bot.slices), 1)
        return bot, state, bot.slices[0]

    def test_buy_fill_creates_slice_at_fill_price(self):
        bot, _, sl = self._bot_with_slice(buy_px=int(P0 * 1.0002))
        self.assertEqual(sl["buy_px"], int(P0 * 1.0002))
        self.assertEqual(sl["cost"], 100_000_000)

    def test_sell_at_tp(self):
        bot, state, sl = self._bot_with_slice()
        tp_close = sl["buy_px"] * 10015 // 10000
        b = batch(2, tp_close, cash=900_000_000,
                  positions=[(sl["qty"], sl["cost"])])
        state.apply_batch(b)
        orders = bot.on_batch(state, b)
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["side"], "sell")
        self.assertEqual(int(orders[0]["qty"]), sl["qty"])

    def test_no_sell_before_tp(self):
        bot, state, sl = self._bot_with_slice()
        below = sl["buy_px"] * 10014 // 10000
        # Cash 0 blocks any new buy, so only a (wrong) sell could appear.
        b = batch(2, below, cash=0,
                  positions=[(sl["qty"], sl["cost"])])
        state.apply_batch(b)
        self.assertEqual(bot.on_batch(state, b), [])

    def test_sell_fill_removes_slice_and_frees_level(self):
        bot, state, sl = self._bot_with_slice()
        tp_close = sl["buy_px"] * 10015 // 10000
        b = batch(2, tp_close, cash=900_000_000,
                  positions=[(sl["qty"], sl["cost"])])
        state.apply_batch(b)
        orders = bot.on_batch(state, b)
        cid = orders[0]["client_id"]
        f = fill_sell(cid, sl["qty"], tp_close, 100_150_000)
        b3 = batch(3, tp_close, fills=[f], cash=1_000_150_000)
        state.apply_batch(b3)
        bot._apply_fills(b3)
        self.assertEqual(bot.slices, [])
        self.assertEqual(bot.open_levels, {})

    def test_rejected_buy_frees_level(self):
        bot = GridBot()
        state = makefun_bars.BarsState(hello())
        b0 = batch(0, P0)
        state.apply_batch(b0)
        orders = bot.on_batch(state, b0)
        cid = orders[0]["client_id"]
        b1 = batch(1, P0, fills=[reject(cid, "buy")])
        state.apply_batch(b1)
        bot._apply_fills(b1)
        self.assertEqual(bot.slices, [])
        self.assertEqual(bot.open_levels, {})
        # The level is free again: the next bar buys it back.
        b2 = batch(2, P0)
        state.apply_batch(b2)
        self.assertEqual(len(bot.on_batch(state, b2)), 1)

    def test_rejected_sell_keeps_slice_and_retries(self):
        bot, state, sl = self._bot_with_slice()
        tp_close = sl["buy_px"] * 10015 // 10000
        b = batch(2, tp_close, cash=900_000_000,
                  positions=[(sl["qty"], sl["cost"])])
        state.apply_batch(b)
        orders = bot.on_batch(state, b)
        cid = orders[0]["client_id"]
        b3 = batch(3, tp_close, fills=[reject(cid, "sell")],
                   cash=900_000_000, positions=[(sl["qty"], sl["cost"])])
        state.apply_batch(b3)
        orders3 = bot.on_batch(state, b3)
        self.assertEqual(len(bot.slices), 1)
        self.assertEqual(len(orders3), 1)
        self.assertEqual(orders3[0]["side"], "sell")

    def test_sells_block_buys_same_bar(self):
        bot, state, sl = self._bot_with_slice()
        # TP hit AND a lower level is free: only the sell goes out.
        tp_close = sl["buy_px"] * 10015 // 10000
        b = batch(2, tp_close, cash=900_000_000,
                  positions=[(sl["qty"], sl["cost"])])
        state.apply_batch(b)
        orders = bot.on_batch(state, b)
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["side"], "sell")


class TestRiskAndEndgame(unittest.TestCase):
    def test_position_cap_blocks_buys(self):
        bot = GridBot()
        # Fill the book with 10 slices of ~$100 each (position ~$1,003).
        state = makefun_bars.BarsState(hello())
        bot.anchor = P0
        for i in range(10):
            # Bought above the close so no take-profit triggers in this test.
            bot.slices.append({"qty": 1700000, "buy_px": P0 + i * 1000000,
                               "cost": 100_000_000, "k": -i})
            bot.open_levels[-i] = 1
        b = batch(0, P0, cash=1_000_000_000,
                  positions=[(1700000, 100_000_000)] * 10)
        state.apply_batch(b)
        self.assertEqual(bot.on_batch(state, b), [])

    def test_cash_check_blocks_buy(self):
        bot = GridBot()
        state = makefun_bars.BarsState(hello())
        b = batch(0, P0, cash=50_000_000)
        state.apply_batch(b)
        # Anchor buy needs $100 cash; only $50 is held.
        self.assertEqual(bot.on_batch(state, b), [])

    def test_max_weight_blocks_buy_when_equity_low(self):
        bot = GridBot()
        state = makefun_bars.BarsState(hello())
        # Equity $950 but a $900 position: no room for another $100 slice.
        # Cash is $100 so the cash check passes; only max_weight blocks.
        bot.slices.append({"qty": 1500000, "buy_px": P0, "cost": 900_000_000, "k": 0})
        b = batch(0, P0, cash=100_000_000,
                  positions=[(1500000, 900_000_000)])
        # Force the equity the harness reports: cash 100 + position ~885.
        state.apply_batch(b)
        state.equity = 950_000_000
        self.assertEqual(bot.on_batch(state, b), [])

    def test_endgame_no_buys_after_1425(self):
        bot = GridBot()
        closes = [P0] * 1427
        out = drive(bot, closes)
        buys_late = [o for orders in out[1426:] for o in orders if o["side"] == "buy"]
        self.assertEqual(buys_late, [])

    def test_endgame_flatten_from_1435(self):
        bot = GridBot()
        state = makefun_bars.BarsState(hello())
        bot.anchor = P0
        bot.slices.append({"qty": 123456, "buy_px": P0, "cost": 100_000_000, "k": 0})
        b = batch(1435, P0, cash=900_000_000, positions=[(123456, 100_000_000)])
        state.apply_batch(b)
        state.seq = 1435
        orders = bot.on_batch(state, b)
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["side"], "sell")
        self.assertEqual(int(orders[0]["qty"]), 123456)


class TestDonchianGate(unittest.TestCase):
    def test_gate_blocks_buy_at_fresh_low(self):
        bot = GridBot({"donchian_on": True, "donchian_lookback": 20})
        state = makefun_bars.BarsState(hello())
        # 20 bars grinding down; the last close is the 20-bar low.
        closes = [int(P0 * (1 - 0.0001 * i)) for i in range(20)]
        for seq, c in enumerate(closes):
            b = batch(seq, c)
            state.apply_batch(b)
            bot.on_batch(state, b)
        # Anchor buy happened on bar 0; the gate must block later buys
        # while each new close is the fresh low.
        buys = 0
        for seq in range(20, 25):
            c = int(P0 * (1 - 0.0001 * seq))
            b = batch(seq, c)
            state.apply_batch(b)
            buys += sum(1 for o in bot.on_batch(state, b) if o["side"] == "buy")
        self.assertEqual(buys, 0)

    def test_gate_off_allows_buy_at_low(self):
        bot = GridBot({"donchian_on": False})
        drop = int(P0 * (1 - 0.0030))
        out = drive(bot, [P0, drop])
        buys = [o for orders in out for o in orders if o["side"] == "buy"]
        self.assertEqual(len(buys), 2)


class TestDeterminismAndHygiene(unittest.TestCase):
    def _price_path(self, n=300):
        # Deterministic wiggle: integer sine-like path, no randomness.
        out = []
        for i in range(n):
            wob = int(4000000 * math.sin(i / 9.0) + 1500000 * math.sin(i / 3.7))
            out.append(P0 + wob - i * 20000)
        return out

    def test_two_runs_identical_orders(self):
        closes = self._price_path()
        first = drive(GridBot(), closes)
        second = drive(GridBot(), closes)
        self.assertEqual(first, second)

    def test_two_runs_identical_order_bytes(self):
        closes = self._price_path()
        def run():
            bot = GridBot()
            state = makefun_bars.BarsState(hello())
            lines = []
            for seq, c in enumerate(closes):
                b = batch(seq, c)
                state.apply_batch(b)
                orders = bot.on_batch(state, b)
                lines.append(makefun_bars.encode_reply(seq, state.to_orders(orders)))
            return "".join(lines)
        self.assertEqual(run(), run())

    def test_no_banned_modules(self):
        with open(os.path.join(ROOT, "main.py")) as f:
            src = f.read()
        for banned in ("import time", "import socket", "import random",
                       "import urllib", "os.environ", "open(", "time.time",
                       "random.", "socket."):
            self.assertNotIn(banned, src, "banned pattern in main.py: %s" % banned)

    def test_vendor_sdk_byte_identical_to_kit(self):
        kit = os.path.join(os.path.dirname(os.path.dirname(ROOT)),
                           "btc-race-4h-20261129-1500-kit",
                           "sdk", "makefun_bars.py")
        with open(kit, "rb") as f:
            kit_sha = hashlib.sha256(f.read()).hexdigest()
        with open(os.path.join(ROOT, "vendor", "makefun_bars.py"), "rb") as f:
            ven_sha = hashlib.sha256(f.read()).hexdigest()
        self.assertEqual(ven_sha, kit_sha)

    def test_protocol_subprocess(self):
        proc = subprocess.Popen(
            [sys.executable, "-P", "-s", "main.py"],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)
        try:
            inp = [hello()]
            for seq in range(5):
                inp.append(batch(seq, P0 - seq * 100000))
            inp.append({"type": "done", "seq": 5, "reason": "end_of_data",
                        "account": {"cash_quote_units": "1000000000",
                                    "positions": [],
                                    "equity_quote_units": "1000000000"}})
            out, err = proc.communicate("\n".join(json.dumps(m) for m in inp) + "\n",
                                        timeout=30)
            self.assertEqual(proc.returncode, 0, "stderr: %s" % err[-500:])
            lines = [json.loads(x) for x in out.strip().split("\n") if x.strip()]
            self.assertEqual(len(lines), 5)
            for seq, line in enumerate(lines):
                self.assertEqual(line["type"], "reply")
                self.assertEqual(line["seq"], seq)
                self.assertLessEqual(len(line["orders"]), 16)
        finally:
            if proc.poll() is None:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
