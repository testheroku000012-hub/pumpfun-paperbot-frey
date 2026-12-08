"""Early organic probe + profit-gated pyramid paper bot for pump.fun replay.

Strategy, in one paragraph: most bonding-curve coins pump once and die, so the
bot only risks a tiny probe (bounded by the 1%-of-real-reserve order cap) on
young coins that already show organic demand -- real SOL reserve in a small
band, net buy flow over the last ~600 slots, several fresh buyers, price not
far below its peak. Capital only scales into a coin after the position itself
is in profit (pyramid steps at +40%, +100%, +220% mark return, each gated on
flow not reversing), because confirmed winners are the only ones worth size.
Exits are a wide trailing stop from the position peak (normal pump.fun noise
is 20-30%), a deep disaster stop, a partial take-profit at +160%, and a stale
rotation that frees the slot when a probe goes nowhere for a long stretch.
A quota sleeve places tiny short-hold round trips on liquid coins only when
the distinct-mint round-trip pace falls behind the guardrail schedule, so the
entry always clears the minimum-activity bar without churning for its own sake.

Deterministic: no clock, no environment, no randomness; every decision is a
pure function of the hello/batch stream. Standard library only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# --- probe entry (young, organic, small real reserve) ---
PROBE_RMIN = 1.2          # SOL of real reserve
PROBE_RMAX = 4.5
PROBE_NET_FLOW = 0.4      # SOL net buy flow over FLOW_WIN slots
PROBE_NEW_BUYERS = 3
PROBE_AGE_MAX = 4000      # slots since CreateEvent
PROBE_MAX_BELOW_PEAK = 0.35
PROBE_STAKE_CAP = 0.06    # SOL; the 1% reserve cap usually binds first
FLOW_WIN = 600            # slots

# --- exits ---
TRAIL = 0.34              # trailing stop from position peak price
STOP = 0.85               # disaster stop on mark return
STALE_HOLD = 32000        # slots before a flat probe is rotated out
STALE_RET = 0.08
TP_RET = 1.6              # partial take-profit trigger (mark return)
TP_FRAC = 0.4
RIDE_REAL = 80.0          # near completion: let the harness close it

# --- profit-gated pyramid: (mark return needed, SOL to add) ---
PYR_STEPS = ((0.4, 0.2), (1.0, 0.45), (2.2, 0.9))
PYR_GAP = 120             # min slots between adds
MAX_STAKE = 2.5           # SOL per coin, all tranches together

# --- quota sleeve (guardrail pace keeper) ---
QUOTA_TARGET = 24         # distinct-mint round trips to pace toward
QUOTA_STAKE = 0.025       # SOL
QUOTA_HOLD = 420          # slots
QUOTA_RMIN = 8.0          # only liquid coins
WINDOW_SLOTS = 100800     # ~6 hours of slots; pace reference only

SLIP_BUY_BPS = 800
SLIP_SELL_BPS = 10000


class Coin:
    """Per-mint market state rebuilt from the event stream."""

    __slots__ = ("created", "peak_price", "trades", "buy_cum", "sell_cum",
                 "buyers", "hist", "complete")

    def __init__(self, slot):
        self.created = slot
        self.peak_price = 0.0
        self.trades = 0
        self.buy_cum = 0.0
        self.sell_cum = 0.0
        self.buyers = set()
        self.hist = []        # (slot, price, buy_cum, sell_cum, n_buyers)
        self.complete = False


class Bot:
    def __init__(self):
        self.coins = {}
        self.meta = {}        # mint -> position metadata
        self.cooldown = {}    # mint -> slot when it may be re-entered
        self.roundtrips = set()
        self.bought = {}      # mint -> SOL spent on current position (from fills)
        self.attempted = {}   # mint -> slot of last entry order (anti-retry)
        self.first_slot = None

    # -- market state -----------------------------------------------------
    def _coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(slot)
            self.coins[mint] = c
        return c

    def _ingest(self, batch):
        changed = []
        for e in batch["events"]:
            mint = e["mint"]
            c = self._coin(mint, e["slot"])
            kind = e["event"]
            if kind == "CreateEvent":
                c.created = e["slot"]
            elif kind == "TradeEvent":
                vsol = int(e["virtual_quote_reserves"]) / LAMPORTS
                vtok = float(e["virtual_token_reserves"])
                price = vsol / vtok if vtok else 0.0
                sol = int(e["sol_amount"]) / LAMPORTS
                if e["is_buy"]:
                    c.buy_cum += sol
                    c.buyers.add(e["user"])
                else:
                    c.sell_cum += sol
                c.trades += 1
                if price > c.peak_price:
                    c.peak_price = price
                c.hist.append((e["slot"], price, c.buy_cum, c.sell_cum, len(c.buyers)))
                if len(c.hist) > 6000:
                    c.hist = c.hist[-3000:]
            else:  # CompleteEvent
                c.complete = True
            changed.append(mint)
        for f in batch["fills"]:
            if f["status"] != "filled":
                if f["side"] == "buy":
                    # a refused entry is not retried into the same move
                    self.cooldown[f["mint"]] = f["slot"] + 1500
                continue
            mint = f["mint"]
            if f["side"] == "buy":
                self.bought[mint] = self.bought.get(mint, 0.0) + int(f["quote_lamports"]) / LAMPORTS
            else:
                if self.bought.get(mint, 0.0) >= 0.01:
                    self.roundtrips.add(mint)
        return changed

    def _flow(self, c, slot):
        """Net flow / price change / fresh buyers over the last FLOW_WIN slots."""
        h = c.hist
        if not h:
            return None
        target = slot - FLOW_WIN
        if h[0][0] > target:
            base = (c.created, 30.0 / 1.073e15, 0.0, 0.0, 0)
        else:
            lo, hi = 0, len(h) - 1
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if h[mid][0] <= target:
                    lo = mid
                else:
                    hi = mid - 1
            base = h[lo]
        last = h[-1]
        return {
            "net": (last[2] - base[2]) - (last[3] - base[3]),
            "buy": last[2] - base[2],
            "price_chg": last[1] / base[1] - 1 if base[1] else 0.0,
            "new_buyers": last[4] - base[4],
        }

    @staticmethod
    def _price(state, mint):
        curve = state.curves.get(mint)
        if curve is None or not curve.virtual_token_reserves:
            return 0.0
        return (curve.virtual_quote_reserves / LAMPORTS) / curve.virtual_token_reserves

    @staticmethod
    def _real(state, mint):
        curve = state.curves.get(mint)
        return curve.real_quote_reserves / LAMPORTS if curve else 0.0

    # -- decision ---------------------------------------------------------
    def on_batch(self, state, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        changed = self._ingest(batch)
        positions = state.positions
        pending_mints = {p.order["mint"] for p in state.pending.values()
                         if p.order["side"] == "buy"}
        orders = []
        cash = state.free_cash_lamports() / LAMPORTS

        for mint in list(self.meta):
            if mint not in positions and mint not in pending_mints \
                    and slot - self.meta[mint]["entry_slot"] > 30:
                del self.meta[mint]
                self.bought.pop(mint, None)

        # exits, partial take-profit, pyramid adds
        for mint in sorted(positions):
            pos = positions[mint]
            price = self._price(state, mint)
            if price <= 0:
                continue
            meta = self.meta.setdefault(mint, {
                "entry_slot": slot, "peak": price, "tier": "P",
                "level": 0, "last_add": 0, "tp_done": False,
            })
            if price > meta["peak"]:
                meta["peak"] = price
            cost = pos.cost_lamports / LAMPORTS
            mark = pos.token_amount * price
            ret = mark / cost - 1 if cost else 0.0
            hold = slot - meta["entry_slot"]
            dd = 1 - price / meta["peak"] if meta["peak"] else 0.0
            real = self._real(state, mint)

            if meta["tier"] == "C":
                if hold >= QUOTA_HOLD or ret <= -0.10 or ret >= 0.12:
                    orders.append(self._sell(mint, pos.token_amount))
                    if self.bought.get(mint, 0.0) >= 0.01:
                        self.roundtrips.add(mint)
                    self.cooldown[mint] = slot + 20000
                    self.meta.pop(mint, None)
                continue

            sell = False
            if real >= RIDE_REAL:
                sell = False  # ride into the completion close
            elif ret <= -STOP:
                sell = True
            elif dd >= TRAIL and hold >= 40:
                sell = True
            elif hold >= STALE_HOLD and ret < STALE_RET:
                sell = True
            if sell:
                orders.append(self._sell(mint, pos.token_amount))
                if self.bought.get(mint, 0.0) >= 0.01:
                    self.roundtrips.add(mint)
                self.cooldown[mint] = slot + 4000
                self.meta.pop(mint, None)
                continue

            if not meta["tp_done"] and ret >= TP_RET and real < 76.0:
                orders.append(self._sell(mint, int(pos.token_amount * TP_FRAC)))
                meta["tp_done"] = True
                if self.bought.get(mint, 0.0) >= 0.01:
                    self.roundtrips.add(mint)
                continue

            lvl = meta["level"]
            if self.bought.get(mint, 0.0) > 0 and lvl < len(PYR_STEPS) and slot - meta["last_add"] >= PYR_GAP and dd <= 0.15:
                need_ret, add = PYR_STEPS[lvl]
                if ret >= need_ret:
                    flow = self._flow(self.coins[mint], slot)
                    if flow and flow["net"] > -0.2:
                        spent = self.bought.get(mint, cost)
                        amt = min(real * 0.01 * 0.95, add, MAX_STAKE - spent)
                        if amt >= 0.02 and cash >= amt + 0.001 and len(orders) < 16:
                            orders.append(self._buy(mint, amt))
                            meta["level"] = lvl + 1
                            meta["last_add"] = slot
                            cash -= amt

        # new entries
        selling = {o["mint"] for o in orders if o["side"] == "sell"}
        committed = len([m for m in positions if m not in selling]) \
            + len(pending_mints - set(positions))
        slots_free = state.hello["caps"]["max_open_positions"] - committed
        if slots_free <= 0:
            return orders[:16]

        elapsed = min(1.0, (slot - self.first_slot) / WINDOW_SLOTS)
        quota_needed = len(self.roundtrips) + len(positions) \
            < QUOTA_TARGET * max(elapsed, 0.12)
        quota_open = sum(1 for m in positions
                         if self.meta.get(m, {}).get("tier") == "C")

        cands = []
        seen = set()
        for mint in changed:
            if mint in seen:
                continue
            seen.add(mint)
            if mint in positions or mint in pending_mints:
                continue
            if self.cooldown.get(mint, 0) > slot:
                continue
            if slot - self.attempted.get(mint, -10**9) < 1500:
                continue
            c = self.coins[mint]
            if c.complete or c.trades < 5:
                continue
            real = self._real(state, mint)
            price = self._price(state, mint)
            if price <= 0 or not c.peak_price:
                continue
            below = 1 - price / c.peak_price
            flow = self._flow(c, slot)
            if not flow:
                continue
            age = slot - c.created
            if age <= PROBE_AGE_MAX and PROBE_RMIN <= real <= PROBE_RMAX \
                    and flow["net"] >= PROBE_NET_FLOW \
                    and flow["new_buyers"] >= PROBE_NEW_BUYERS \
                    and below <= PROBE_MAX_BELOW_PEAK:
                score = 10 + flow["net"] * (1 + 0.1 * flow["new_buyers"]) / (1 + real)
                cands.append((-score, mint, "P"))
            elif quota_needed and quota_open < 2 and real >= QUOTA_RMIN \
                    and mint not in self.roundtrips and flow["buy"] >= 0.25 \
                    and flow["net"] > -0.3 and below <= 0.35:
                cands.append((-flow["buy"] * 0.01, mint, "C"))
        cands.sort()

        for _neg_score, mint, tier in cands:
            if slots_free <= 0 or len(orders) >= 16:
                break
            real = self._real(state, mint)
            amt = min(real * 0.01 * 0.95,
                      QUOTA_STAKE if tier == "C" else PROBE_STAKE_CAP)
            if amt < 0.012 or cash < amt + 0.001:
                continue
            orders.append(self._buy(mint, amt))
            self.attempted[mint] = slot
            self.meta[mint] = {
                "entry_slot": slot, "peak": self._price(state, mint),
                "tier": tier, "level": 0, "last_add": slot, "tp_done": False,
            }
            cash -= amt
            slots_free -= 1
            if tier == "C":
                quota_open += 1
        return orders[:16]

    @staticmethod
    def _buy(mint, amt_sol):
        return {"side": "buy", "mint": mint,
                "quote_lamports": int(amt_sol * LAMPORTS),
                "max_slippage_bps": SLIP_BUY_BPS}

    @staticmethod
    def _sell(mint, tokens):
        return {"side": "sell", "mint": mint,
                "token_amount": int(tokens),
                "max_slippage_bps": SLIP_SELL_BPS}


def main():
    bot = Bot()

    def on_batch(state, batch):
        try:
            return bot.on_batch(state, batch)
        except Exception as exc:  # never die mid-replay on one bad batch
            print(f"batch {batch.get('seq')} skipped: {exc!r}", file=sys.stderr)
            return []

    makefun_bot.run(on_batch)


if __name__ == "__main__":
    main()
