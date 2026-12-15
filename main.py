"""Second Wind: a deterministic pump.fun paper-trading bot.

Protocol: agent-fun/replay/v2. The harness sends a hello message, then one
batch per slot (events, marks, fills, account); this bot answers every batch
with a list of orders. It is a pure function of the batches it has seen: no
clock, no randomness, no network, no environment reads.

Idea, in one breath: most fresh pump.fun curves die, and chasing the first
vertical candle pays the dump. So this bot only buys a coin that has already
proven demand (many distinct buyers, real SOL in the curve, a real run up
from its first print), then pulled back a healthy amount from its peak, and
whose buy flow is re-accelerating right now -- the second wind, not the
first gust. Winners are trailed, losers are cut quickly, and anything that
goes nowhere is sold so the five position slots keep rotating. A small
"probe" lane guarantees the twenty-coin round-trip guardrail even in a
quiet window. Position size is a small slice of the 10 SOL capital, which
keeps maximum drawdown far below the 50% guardrail by construction.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters -------------------------------------------------------
MIN_AGE_SLOTS = 500 # let the coin prove itself first
MAX_AGE_SLOTS = 60_000 # stale coins rarely get a second wind
MIN_TRADES = 18
MIN_BUYERS = 9
MIN_REAL_SOL = 4.0 # real quote reserves, in SOL
MIN_RUNUP = 2.1                # peak price / first price
MIN_STILL_UP = 1.35            # current price / first price
PULLBACK_MIN = 0.04            # fraction below peak
PULLBACK_MAX = 0.30            # deeper than this is usually a rug in progress
FLOW_RATIO = 2.1               # decayed buy flow vs sell flow
FLOW_MIN_SOL = 0.8             # decayed buy flow floor, in SOL
MAX_SELL_SHARE = 0.48 # lifetime sell volume share
MAX_ATTEMPTS = 2               # entries per coin
COOLDOWN_SLOTS = 1_500         # rest after selling a coin

# --- sizing --------------------------------------------------------------
BASE_STAKE = int(0.025 * SOL)  # small bets: fees and slippage tax size,
MIN_STAKE = int(0.015 * SOL)   # and the prize only needs PnL above zero
CAP_FRACTION = 0.92            # stay under the per-batch size cap
SLIPPAGE_BPS = 600

# --- exits ---------------------------------------------------------------
TAKE_PROFIT = 0.45             # +45%: bank it, most curves fade after
TRAIL_ARM = 0.20               # trailing stop arms at +20%
TRAIL_DROP = 0.14              # sell if price falls 14% from its peak
STOP_LOSS = -0.08              # tight: fill latency makes stops slip
MAX_HOLD_SLOTS = 3_500
STAGNANT_SLOTS = 1_800
STAGNANT_RET = 0.03

# --- guardrail probe lane -------------------------------------------------
PROBE_AFTER_SLOTS = 12_000 # start probing if coins traded lag behind
PROBE_TARGET = 24              # distinct coins bought (guardrail is 20)
PROBE_STAKE = int(0.015 * SOL)
PROBE_HOLD_SLOTS = 700
PROBE_TAKE = 0.10
PROBE_STOP = -0.10


class Coin:
    """Running tape statistics for one mint."""

    __slots__ = (
        "first_slot", "first_price", "peak_price", "trades", "buyers",
        "buy_vol", "sell_vol", "flow_buy", "flow_sell", "last_slot", "prices",
    )

    def __init__(self, slot, price):
        self.first_slot = slot
        self.first_price = price
        self.peak_price = price
        self.trades = 0
        self.buyers = set()
        self.buy_vol = 0.0
        self.sell_vol = 0.0
        self.flow_buy = 0.0
        self.flow_sell = 0.0
        self.last_slot = slot
        self.prices = []       # last trade prices, oldest first, capped


class Position:
    """What we remember about a coin we bought (or are buying)."""

    __slots__ = ("entry_slot", "entry_price", "peak_price", "probe")

    def __init__(self, slot, price, probe):
        self.entry_slot = slot
        self.entry_price = price
        self.peak_price = price
        self.probe = probe


coins = {}
held = {}          # mint -> Position
attempts = {}      # mint -> entries so far
cooldown = {}      # mint -> slot when it may be bought again
bought_mints = set()
start_slot = None
last_probe_slot = -10**9


def curve_price(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def is_buy(event):
    value = event.get("is_buy")
    return value is True or value == "True" or value == "true"


def note_event(state, event):
    """Fold one tape event into the per-coin statistics."""
    mint = event.get("mint")
    if not mint:
        return
    curve = state.curves.get(mint)
    price = curve_price(curve)
    if price <= 0:
        return
    slot = event.get("slot", state.slot)
    coin = coins.get(mint)
    if coin is None:
        coin = Coin(slot, price)
        coins[mint] = coin
    coin.last_slot = slot
    if price > coin.peak_price:
        coin.peak_price = price
    if event.get("event") != "TradeEvent":
        return
    coin.trades += 1
    coin.prices.append(price)
    if len(coin.prices) > 40:
        del coin.prices[: len(coin.prices) - 40]
    try:
        volume = int(event.get("quote_amount") or event.get("sol_amount") or 0) / SOL
    except (TypeError, ValueError):
        volume = 0.0
    coin.flow_buy *= 0.92
    coin.flow_sell *= 0.92
    if is_buy(event):
        coin.buy_vol += volume
        coin.flow_buy += volume
        user = event.get("user")
        if user:
            coin.buyers.add(user)
    else:
        coin.sell_vol += volume
        coin.flow_sell += volume


def pending_mints(state, side):
    return {p.order["mint"] for p in state.pending.values() if p.order["side"] == side}


def exit_orders(state):
    """Sell rules for everything currently held."""
    orders = []
    selling = pending_mints(state, "sell")
    for mint in sorted(state.positions):
        position = held.get(mint)
        curve = state.curves.get(mint)
        price = curve_price(curve)
        if position is None or price <= 0 or mint in selling:
            continue
        if price > position.peak_price:
            position.peak_price = price
        holding = state.positions[mint]
        entry = position.entry_price
        if holding.token_amount > 0 and holding.cost_lamports > 0:
            entry = holding.cost_lamports / holding.token_amount
        ret = price / entry - 1.0 if entry > 0 else 0.0
        peak_ret = position.peak_price / entry - 1.0 if entry > 0 else 0.0
        age = state.slot - position.entry_slot
        reason = None
        if position.probe:
            if ret >= PROBE_TAKE or ret <= PROBE_STOP or age >= PROBE_HOLD_SLOTS:
                reason = "probe"
        elif ret >= TAKE_PROFIT:
            reason = "take"
        elif peak_ret >= TRAIL_ARM and price <= position.peak_price * (1.0 - TRAIL_DROP):
            reason = "trail"
        elif ret <= STOP_LOSS:
            reason = "stop"
        elif age >= MAX_HOLD_SLOTS:
            reason = "time"
        elif age >= STAGNANT_SLOTS and ret < STAGNANT_RET:
            reason = "stagnant"
        if reason is None:
            continue
        orders.append({
            "side": "sell",
            "mint": mint,
            "token_amount": holding.token_amount,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        cooldown[mint] = state.slot + COOLDOWN_SLOTS
        del held[mint]
    return orders


def candidate_score(state, mint):
    """Score a fresh-signal coin, or return None if it fails a filter."""
    coin = coins.get(mint)
    curve = state.curves.get(mint)
    if coin is None or curve is None or curve.complete:
        return None
    price = curve_price(curve)
    if price <= 0 or coin.first_price <= 0:
        return None
    age = state.slot - coin.first_slot
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return None
    if coin.trades < MIN_TRADES or len(coin.buyers) < MIN_BUYERS:
        return None
    if curve.real_quote_reserves < MIN_REAL_SOL * SOL:
        return None
    runup = coin.peak_price / coin.first_price
    if runup < MIN_RUNUP:
        return None
    if price / coin.first_price < MIN_STILL_UP:
        return None
    pullback = 1.0 - price / coin.peak_price
    if pullback < PULLBACK_MIN or pullback > PULLBACK_MAX:
        return None
    # Do not chase a vertical spike: if price just jumped more than 25%
    # over roughly the last ten trades, the fill will land on the dump.
    if len(coin.prices) >= 10 and price > coin.prices[-10] * 1.25:
        return None
    if coin.flow_buy < FLOW_MIN_SOL:
        return None
    if coin.flow_buy < FLOW_RATIO * max(coin.flow_sell, 0.01):
        return None
    total_vol = coin.buy_vol + coin.sell_vol
    if total_vol > 0 and coin.sell_vol / total_vol > MAX_SELL_SHARE:
        return None
    if attempts.get(mint, 0) >= MAX_ATTEMPTS:
        return None
    if state.slot < cooldown.get(mint, 0):
        return None
    # Prefer deep liquidity, broad buyer base, a mid-sized pullback and
    # strong fresh buy flow. All terms are bounded so no single one rules.
    depth = min(curve.real_quote_reserves / (40.0 * SOL), 1.0)
    breadth = min(len(coin.buyers) / 40.0, 1.0)
    dip = 1.0 - abs(pullback - 0.25) / 0.25
    flow = min(coin.flow_buy / 4.0, 1.0)
    return 2.0 * depth + 1.5 * breadth + 1.0 * dip + 1.5 * flow


def probe_candidate(state, fresh):
    """A liquid coin for a guardrail probe buy, or None."""
    best = None
    for mint in fresh:
        curve = state.curves.get(mint)
        coin = coins.get(mint)
        if curve is None or coin is None or curve.complete:
            continue
        if mint in bought_mints or mint in held:
            continue
        if curve.real_quote_reserves < 2.0 * SOL:
            continue
        if coin.trades < 10 or len(coin.buyers) < 5:
            continue
        key = (curve.real_quote_reserves, mint)
        if best is None or key > best[0]:
            best = (key, mint)
    return best[1] if best else None


def entry_orders(state, batch, room):
    """Buy rules: ranked second-wind candidates, then the probe lane."""
    if room <= 0:
        return []
    fresh = []
    seen = set()
    for event in batch["events"]:
        mint = event.get("mint")
        if mint and mint not in seen and event.get("event") == "TradeEvent" and is_buy(event):
            seen.add(mint)
            fresh.append(mint)
    busy = set(state.positions) | pending_mints(state, "buy") | set(held)
    scored = []
    for mint in fresh:
        if mint in busy:
            continue
        score = candidate_score(state, mint)
        if score is not None:
            scored.append((-score, mint))
    scored.sort()

    orders = []
    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    for neg_score, mint in scored:
        if len(orders) >= room:
            break
        cap = int(state.max_buy_lamports(mint) * CAP_FRACTION)
        scale = 0.85 + 0.05 * (-neg_score)
        stake = min(int(BASE_STAKE * scale), cap)
        if stake < MIN_STAKE or free < stake + tx:
            continue
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": stake,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        free -= stake + tx
        attempts[mint] = attempts.get(mint, 0) + 1
        bought_mints.add(mint)
        price = curve_price(state.curves.get(mint))
        held[mint] = Position(state.slot, price, probe=False)

    # Probe pacing: the final window is about six hours, so aim to have
    # roughly one distinct coin per 3,500 slots, capped at the target.
    # Probes are spaced out and never take the last position slots, so
    # they cannot crowd out real second-wind entries.
    global last_probe_slot
    elapsed = state.slot - (start_slot if start_slot is not None else state.slot)
    desired = min(PROBE_TARGET, 4 + elapsed // 3_500)
    if (
        not orders
        and room >= 3
        and elapsed >= PROBE_AFTER_SLOTS
        and len(bought_mints) < desired
        and state.slot - last_probe_slot >= 2_500
    ):
        mint = probe_candidate(state, [m for m in fresh if m not in busy])
        if mint is not None:
            cap = int(state.max_buy_lamports(mint) * CAP_FRACTION)
            stake = min(PROBE_STAKE, cap)
            if stake >= int(0.011 * SOL) and free >= stake + tx:
                orders.append({
                    "side": "buy",
                    "mint": mint,
                    "quote_lamports": stake,
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                attempts[mint] = attempts.get(mint, 0) + 1
                bought_mints.add(mint)
                last_probe_slot = state.slot
                price = curve_price(state.curves.get(mint))
                held[mint] = Position(state.slot, price, probe=True)
    return orders


def on_batch(state, batch):
    global start_slot
    if start_slot is None:
        start_slot = state.slot
    for event in batch["events"]:
        note_event(state, event)
    # Forget bookkeeping for positions that vanished (complete / flattened).
    for mint in list(held):
        if mint not in state.positions and mint not in pending_mints(state, "buy"):
            if state.slot - held[mint].entry_slot > 10:
                del held[mint]
    orders = exit_orders(state)
    caps = state.hello["caps"]
    room = caps["max_open_positions"] - state.committed_position_count()
    room = min(room, caps["max_orders_per_batch"] - len(orders))
    orders.extend(entry_orders(state, batch, room))
    return orders[: caps["max_orders_per_batch"]]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
