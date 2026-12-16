"""Deterministic pump.fun paper-trading bot (agent-fun/replay/v2).

Reads hello/batch/done as newline-delimited JSON on stdin and writes one
reply per batch on stdout.  No network, no clock, no randomness: every
decision is a pure function of the batches seen so far, in batch order.

Strategy in one paragraph: wait for a young bonding curve to prove real
demand (enough SOL in the real reserve, many distinct recent buyers,
buy-dominated flow and a price that has climbed without going vertical),
then take a liquidity-capped momentum position.  At most five positions
are held, each mint is traded at most once (so round trips spread over
many coins), and every position has a hard stop, a trailing stop once it
has run, a take-profit, a liquidity-drop exit and a time stop.  If the
round-trip count is lagging the elapsed window, the entry bar is lowered
and stakes shrink so the minimum-activity guardrail is met with small,
cheap trades instead of a few large ones.
"""

import json
import sys
from collections import deque

LAMPORTS = 1_000_000_000

# --- entry filters -------------------------------------------------------
MIN_REAL_QUOTE = 15 * LAMPORTS          # curve must hold real SOL already
MIN_TRADES = 25                        # trades seen on the curve
MIN_AGE_SLOTS = 15                     # let the first sniper burst settle
MAX_AGE_SLOTS = 4_500                  # ~30 min: older curves rarely restart
FLOW_WINDOW = 160                      # slots of flow kept per mint
MIN_BUY_FLOW = LAMPORTS                # 1.0 SOL of buys inside the window
MIN_BUY_SHARE = 0.62                   # buys / (buys + sells) by volume
MIN_UNIQUE_BUYERS = 8                  # distinct buyers inside the window
MIN_MOMENTUM = 0.06                    # price up at least 6% over ~100 slots
MAX_MOMENTUM = 0.90                    # ...but not already vertical
MOMENTUM_LOOKBACK = 100                # slots

# --- sizing / risk -------------------------------------------------------
MAX_STAKE = 600_000_000                # 0.60 SOL per position at most
MIN_STAKE = 20_000_000                 # 0.02 SOL: above the 0.01 round-trip bar
STOP_LOSS = -0.18
TAKE_PROFIT = 0.28
TRAIL_ARM = 0.15                       # trailing stop arms after +15%
TRAIL_GAP = 0.12                       # sell 12% below the peak price
TIME_STOP_SLOTS = 1_800                # ~17 min without progress -> leave
LIQUIDITY_DROP = 0.72                  # real reserve under 72% of entry -> leave
BUY_SLIPPAGE_BPS = 2_500
SELL_SLIPPAGE_BPS = 3_000
WINDOW_SLOTS = 54_000                  # nominal 6h at ~0.4s per slot
TARGET_ROUND_TRIPS = 24                # guardrail is 20; keep a margin


class Mint:
    """Rolling per-curve state, updated from Trade/Create events."""

    __slots__ = (
        "created_slot", "trades", "complete", "price", "real_quote",
        "flow", "buyers", "prices", "traded",
    )

    def __init__(self, slot):
        self.created_slot = slot
        self.trades = 0
        self.complete = False
        self.price = 0.0
        self.real_quote = 0
        self.flow = deque()            # (slot, signed quote lamports)
        self.buyers = {}               # user -> last buy slot
        self.prices = deque()          # (slot, price), thinned
        self.traded = False            # we already used this mint once

    def note_price(self, slot, virtual_quote, virtual_token, real_quote):
        if virtual_token > 0 and virtual_quote > 0:
            self.price = virtual_quote / virtual_token
            if not self.prices or slot - self.prices[-1][0] >= 8:
                self.prices.append((slot, self.price))
            while self.prices and slot - self.prices[0][0] > 900:
                self.prices.popleft()
        self.real_quote = real_quote

    def momentum(self, slot):
        """Price change versus the sample closest to MOMENTUM_LOOKBACK ago."""
        if not self.prices or self.price <= 0:
            return None
        target = slot - MOMENTUM_LOOKBACK
        best = None
        for s, p in self.prices:
            if best is None or abs(s - target) < abs(best[0] - target):
                best = (s, p)
        if best is None or best[1] <= 0 or slot - best[0] < 40:
            return None
        return self.price / best[1] - 1.0

    def flow_stats(self, slot):
        while self.flow and slot - self.flow[0][0] > FLOW_WINDOW:
            self.flow.popleft()
        buys = sells = 0
        for _, signed in self.flow:
            if signed > 0:
                buys += signed
            else:
                sells -= signed
        recent_buyers = sum(
            1 for s in self.buyers.values() if slot - s <= FLOW_WINDOW
        )
        return buys, sells, recent_buyers


class Bot:
    def __init__(self, hello):
        self.caps = hello["caps"]
        fees = hello["fees"]
        self.tx_fee = int(fees["base_fee_lamports"]) + int(
            fees["priority_fee_lamports"]
        )
        self.cash = int(hello["capital"]["lamports"])
        self.positions = {}            # mint -> (token_amount, cost_lamports)
        self.pending = {}              # client_id -> order dict
        self.mints = {}
        self.entry = {}                # mint -> dict(slot, real_quote, peak)
        self.first_slot = None
        self.round_trips = 0
        self.seq_order = 0

    # -- bookkeeping ------------------------------------------------------
    def _mint(self, mint, slot):
        m = self.mints.get(mint)
        if m is None:
            m = self.mints[mint] = Mint(slot)
        return m

    def _apply(self, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        for fill in batch["fills"]:
            order = self.pending.pop(fill["client_id"], None)
            if fill["status"] == "filled" and fill["side"] == "sell":
                if not fill["client_id"].startswith("_"):
                    self.round_trips += 1
                self.entry.pop(fill["mint"], None)
            elif fill["status"] != "filled" and order is not None:
                # A refused buy frees the mint for one later retry only if
                # we never actually held it.
                if order["side"] == "buy" and fill["mint"] not in self.positions:
                    self.entry.pop(fill["mint"], None)
                    m = self.mints.get(fill["mint"])
                    if m is not None:
                        m.traded = False
        account = batch["account"]
        self.cash = int(account["cash_lamports"])
        self.positions = {
            p["mint"]: (int(p["token_amount"]), int(p["cost_lamports"]))
            for p in account["positions"]
            if int(p["token_amount"]) > 0
        }
        for mark in batch["marks"]:
            m = self._mint(mark["mint"], mark["slot"])
            m.note_price(
                mark["slot"],
                int(mark["virtual_quote_reserves"]),
                int(mark["virtual_token_reserves"]),
                int(mark["real_quote_reserves"]),
            )
        touched = []
        for e in batch["events"]:
            kind = e["event"]
            mint = e["mint"]
            m = self._mint(mint, e["slot"])
            if kind == "CreateEvent":
                m.created_slot = e["slot"]
                m.note_price(
                    e["slot"],
                    int(e["virtual_quote_reserves"]),
                    int(e["virtual_token_reserves"]),
                    0,
                )
            elif kind == "TradeEvent":
                m.trades += 1
                amount = int(e.get("quote_amount") or e.get("sol_amount") or 0)
                if e["is_buy"]:
                    m.flow.append((e["slot"], amount))
                    m.buyers[e["user"]] = e["slot"]
                else:
                    m.flow.append((e["slot"], -amount))
                m.note_price(
                    e["slot"],
                    int(e["virtual_quote_reserves"]),
                    int(e["virtual_token_reserves"]),
                    int(e["real_quote_reserves"]),
                )
                touched.append(mint)
            else:  # CompleteEvent
                m.complete = True
        return slot, touched

    def _free_cash(self):
        free = self.cash
        for order in self.pending.values():
            free -= self.tx_fee
            if order["side"] == "buy":
                free -= order["quote_lamports"]
        return free

    def _committed(self):
        mints = set(self.positions)
        for order in self.pending.values():
            if order["side"] == "buy":
                mints.add(order["mint"])
        return len(mints)

    def _order(self, side, mint, amount):
        self.seq_order += 1
        order = {
            "side": side,
            "client_id": "o%d" % self.seq_order,
            "mint": mint,
            "max_slippage_bps": BUY_SLIPPAGE_BPS if side == "buy" else SELL_SLIPPAGE_BPS,
        }
        if side == "buy":
            order["quote_lamports"] = str(amount)
        else:
            order["token_amount"] = str(amount)
        self.pending[order["client_id"]] = {
            "side": side,
            "mint": mint,
            "quote_lamports": amount if side == "buy" else 0,
        }
        return order

    # -- decisions --------------------------------------------------------
    def _urgency(self, slot):
        """0 = relaxed, 1 = must trade now to reach the round-trip target."""
        elapsed = slot - (self.first_slot or slot)
        expected = TARGET_ROUND_TRIPS * elapsed / WINDOW_SLOTS
        done = self.round_trips + self._committed()
        if done >= TARGET_ROUND_TRIPS:
            return 0.0
        pace = (expected - done) / 6.0
        # In the last third, owing round trips is urgent regardless of pace.
        late = 0.0
        if elapsed > WINDOW_SLOTS * 2 // 3:
            late = min(1.0, (TARGET_ROUND_TRIPS - done) / 8.0)
        return max(0.0, min(1.0, max(pace, late)))

    def _exits(self, slot, budget):
        orders = []
        pending_mints = {o["mint"] for o in self.pending.values()}
        for mint in sorted(self.positions):
            if len(orders) >= budget or mint in pending_mints:
                continue
            m = self.mints.get(mint)
            tokens, cost = self.positions[mint]
            if m is None or m.complete or m.price <= 0 or tokens <= 0 or cost <= 0:
                continue
            info = self.entry.setdefault(
                mint, {"slot": slot, "real_quote": m.real_quote, "peak": m.price}
            )
            info["peak"] = max(info["peak"], m.price)
            gain = m.price * tokens / cost - 1.0
            held = slot - info["slot"]
            # Filler trades (opened only to reach the round-trip guardrail)
            # leave quickly either way so they never block a real position.
            filler_exit = info.get("filler") and (
                held >= 250 or gain >= 0.08 or gain <= -0.08
            )
            reason = (
                filler_exit
                or gain <= STOP_LOSS
                or gain >= TAKE_PROFIT
                or (
                    info["peak"] * tokens / cost - 1.0 >= TRAIL_ARM
                    and m.price <= info["peak"] * (1.0 - TRAIL_GAP)
                )
                or (
                    info["real_quote"] > 0
                    and m.real_quote < info["real_quote"] * LIQUIDITY_DROP
                    and gain < 0.05
                )
                or (held >= TIME_STOP_SLOTS and gain < 0.05)
            )
            if reason:
                orders.append(self._order("sell", mint, tokens))
        return orders

    def _entries(self, slot, touched, budget, urgency):
        if budget <= 0:
            return []
        slots_free = self.caps["max_open_positions"] - self._committed()
        if slots_free <= 0:
            return []
        free = self._free_cash()
        cap_bps = self.caps["max_order_bps_of_real_reserve"]
        # Urgency relaxes the proof-of-demand bar and shrinks stakes.
        min_real = MIN_REAL_QUOTE * (1.0 - 0.78 * urgency)
        min_flow = MIN_BUY_FLOW * (1.0 - 0.85 * urgency)
        min_buyers = max(2, round(MIN_UNIQUE_BUYERS * (1.0 - 0.75 * urgency)))
        min_trades = max(6, round(MIN_TRADES * (1.0 - 0.75 * urgency)))
        min_momentum = MIN_MOMENTUM - 0.11 * urgency
        stake_cap = MAX_STAKE * (1.0 - 0.8 * urgency)

        scored = []
        for mint in dict.fromkeys(touched):  # batch order, de-duplicated
            m = self.mints[mint]
            if (
                m.traded
                or m.complete
                or mint in self.positions
                or m.price <= 0
                or m.trades < min_trades
                or m.real_quote < min_real
            ):
                continue
            age = slot - (m.created_slot if m.created_slot is not None else slot)
            max_age = MAX_AGE_SLOTS * (1.0 + 3.0 * urgency)
            if age < MIN_AGE_SLOTS or age > max_age:
                continue
            buys, sells, buyers = m.flow_stats(slot)
            if buys < min_flow or buyers < min_buyers:
                continue
            if buys + sells > 0 and buys / (buys + sells) < MIN_BUY_SHARE:
                continue
            momentum = m.momentum(slot)
            if momentum is None or not (min_momentum <= momentum <= MAX_MOMENTUM):
                continue
            cap = m.real_quote * cap_bps // 10_000
            stake = int(min(stake_cap, cap * 0.95))
            if stake < MIN_STAKE:
                continue
            # Prefer strong flow from many buyers on a deep curve, with
            # momentum in the middle of the allowed band.
            score = (
                buys / LAMPORTS
                + 0.35 * buyers
                + m.real_quote / (10 * LAMPORTS)
                - 2.0 * abs(momentum - 0.30)
            )
            scored.append((-score, mint, stake, m.real_quote))

        orders = []
        for _neg_score, mint, stake, real_quote in sorted(scored):
            if len(orders) >= min(budget, slots_free):
                break
            if free < stake + self.tx_fee:
                continue
            filler = urgency >= 0.55
            if filler:
                stake = min(stake, 60_000_000)
            orders.append(self._order("buy", mint, stake))
            free -= stake + self.tx_fee
            m = self.mints[mint]
            m.traded = True
            self.entry[mint] = {
                "slot": slot,
                "real_quote": real_quote,
                "peak": m.price,
                "filler": filler,
            }
        return orders

    def on_batch(self, batch):
        slot, touched = self._apply(batch)
        budget = self.caps["max_orders_per_batch"]
        urgency = self._urgency(slot)
        orders = self._exits(slot, budget)
        # Late in the window, stop opening positions that cannot finish a
        # round trip before the flatten, unless we still owe round trips.
        elapsed = slot - (self.first_slot or slot)
        if elapsed < WINDOW_SLOTS - 3_000 or urgency > 0.5:
            orders += self._entries(slot, touched, budget - len(orders), urgency)
        return orders[:budget]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg) if bot is not None else []
            out.write(json.dumps({"type": "reply", "seq": msg["seq"], "orders": orders}) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
