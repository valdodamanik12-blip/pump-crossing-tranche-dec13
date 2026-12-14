"""Pump.fun 6h paper-replay bot: reserve-crossing entries, scaled exits.

Measured facts from the dev window that shape this bot (instant-bundle
graduations, completed in their creation slot and therefore untradeable, are
excluded from all of them):

* The median coin that attracts real SOL still dies; forward returns after
  strength signals are median-negative. The mean is carried by a minority.
* The median coin that crosses a high real-quote-reserve threshold prints a
  materially higher high within minutes, then usually dumps through any
  trailing stop -- and with a 2-slot fill delay the dump gaps through the
  stop, so a pure trailing exit systematically sells the crash, not the high.
* A tight max-slippage on the buy turns it into a limit order: fills that
  would have chased a 2-slot pump are rejected for free.

So: enter on the first crossing of a high real-reserve threshold (a smaller
clip on a lower threshold keeps the round-trip count up in quiet windows),
buy with tight slippage, scale out in tranches into strength (+30%, +80%),
trail what is left, cut hard at -15%, and leave early on a stall, a creator
sell, or a whale sell. No single coin is the strategy; a portfolio of skewed
bets with banked tranches is.

Deterministic: no clock, no environment, no randomness. Time comes from
event block_time. Per-mint state is bounded (recent-trade windows pruned).
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = 1_000_000_000

# --- entry: first crossing of a real-quote-reserve threshold, once ------
LOW_RQ = 10 * SOL            # secondary tier: small clip, keeps count up
LOW_STAKE = 50_000_000      # 0.05 SOL
MIN_RQ = 20 * SOL           # primary tier
MAX_RQ = 85 * SOL           # skip a first crossing that overshoots past this
TARGET_STAKE = 350_000_000  # primary clip is min(per-batch cap, this)
MAX_AGE_SEC = 900
FLOW_SEC = 180
MIN_BUY_VOL = 0             # optional flow filters (0 / 1.0 = off)
MIN_BUY_SHARE = 0.0
MIN_BUYERS = 0
MAX_CREATOR_SHARE = 1.0

# --- sizing ------------------------------------------------------------
MIN_CLIP = 10_000_000       # 0.01 SOL guardrail floor
MAX_ADDS = 1                # 1 = single clip, no pyramiding
ADD_STAKE = 300_000_000     # extra clip when a held coin crosses MIN_RQ
ADD_COOLDOWN_SLOTS = 4
ADD_MIN_GAIN = 0.0
ADD_MAX_GAIN = 0.80

# --- exit --------------------------------------------------------------
TP1_GAIN = 0.20            # sell TP1_FRAC of the holding at +20%
TP1_FRAC = 0.60
TP2_GAIN = 0.50            # sell TP2_FRAC of what is left at +50%
TP2_FRAC = 0.50
TRAIL_STOP = 0.15
TRAIL_ARM = 0.20
HARD_STOP = 0.15
TIME_STOP_SEC = 900
STALL_SEC = 120             # no new high for this long while in profit: leave
STALL_MIN_GAIN = 0.05
BIG_SELL = 300_000_000          # a single sell this large while held: leave
CREATOR_SELL = 200_000_000  # creator sells at least this while held: leave

SLIPPAGE_BPS = 125           # tight: the buy is a limit order, not a chase


class Coin:
    __slots__ = (
        "mint", "created_time", "creator", "trades", "decided_low",
        "decided_high", "entered", "exited", "entry_time", "entry_vwap",
        "peak_since_entry", "peak_time", "spent", "adds", "last_add_slot",
        "sell_pending", "buy_pending", "tp_stage", "exit_now", "added_high",
    )

    def __init__(self, mint, created_time, creator):
        self.mint = mint
        self.created_time = created_time
        self.creator = creator
        self.trades = deque()
        self.decided_low = False
        self.decided_high = False
        self.entered = False
        self.exited = False
        self.entry_time = 0
        self.entry_vwap = 0.0
        self.peak_since_entry = 0.0
        self.peak_time = 0
        self.spent = 0
        self.adds = 0
        self.last_add_slot = -10**9
        self.sell_pending = False
        self.buy_pending = False
        self.tp_stage = 0
        self.exit_now = False
        self.added_high = False


coins = {}
entered_mints = set()
now = 0


def price_of(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def flow_ok(coin, t):
    if MIN_BUY_VOL <= 0 and MIN_BUY_SHARE <= 0 and MIN_BUYERS <= 0 and MAX_CREATOR_SHARE >= 1.0:
        return True
    cutoff = t - FLOW_SEC
    buy_vol = sell_vol = creator_buy = 0
    buyers = set()
    for (tt, is_buy, quote, user) in coin.trades:
        if tt < cutoff:
            continue
        if is_buy:
            buy_vol += quote
            buyers.add(user)
            if user == coin.creator:
                creator_buy += quote
        else:
            sell_vol += quote
    total = buy_vol + sell_vol
    if buy_vol < MIN_BUY_VOL or len(buyers) < MIN_BUYERS:
        return False
    if total > 0 and buy_vol / total < MIN_BUY_SHARE:
        return False
    if buy_vol > 0 and creator_buy > MAX_CREATOR_SHARE * buy_vol:
        return False
    return True


def exit_action(coin, curve, t):
    """Return (fraction_to_sell, is_final) or None."""
    price = price_of(curve)
    if price <= 0 or coin.entry_vwap <= 0:
        return None
    if price > coin.peak_since_entry:
        coin.peak_since_entry = price
        coin.peak_time = t
    gain = price / coin.entry_vwap - 1.0
    if coin.exit_now:
        return (1.0, True)
    if gain <= -HARD_STOP:
        return (1.0, True)
    if coin.tp_stage == 0 and gain >= TP1_GAIN:
        return (TP1_FRAC, False)
    if coin.tp_stage == 1 and gain >= TP2_GAIN:
        return (TP2_FRAC, False)
    if coin.peak_since_entry >= coin.entry_vwap * (1.0 + TRAIL_ARM):
        if price <= coin.peak_since_entry * (1.0 - TRAIL_STOP):
            return (1.0, True)
    if STALL_SEC > 0 and gain >= STALL_MIN_GAIN and t - coin.peak_time >= STALL_SEC:
        return (1.0, True)
    if t - coin.entry_time >= TIME_STOP_SEC:
        return (1.0, True)
    return None


def on_batch(state, batch):
    global now
    slot = batch["slot"]
    touched = []
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        t = int(e.get("block_time") or e.get("timestamp") or 0)
        if t > now:
            now = t
        if kind == "CreateEvent":
            if mint not in coins:
                coins[mint] = Coin(mint, t, e.get("creator"))
            touched.append(mint)
        elif kind == "TradeEvent":
            coin = coins.get(mint)
            if coin is None:
                coin = coins[mint] = Coin(mint, 0, e.get("creator"))
            quote = int(e["quote_amount"])
            coin.trades.append((t, bool(e["is_buy"]), quote, e.get("user")))
            while coin.trades and coin.trades[0][0] < t - FLOW_SEC:
                coin.trades.popleft()
            if coin.entered and not coin.exited and not e["is_buy"]:
                if quote >= BIG_SELL or (e.get("user") == coin.creator and quote >= CREATOR_SELL):
                    coin.exit_now = True
            touched.append(mint)
        else:  # CompleteEvent: the harness closes the position itself
            coin = coins.get(mint)
            if coin is not None:
                coin.exited = True
    for f in batch["fills"]:
        coin = coins.get(f["mint"])
        if coin is None:
            continue
        if f["side"] == "buy":
            coin.buy_pending = False
        else:
            coin.sell_pending = False
    for mint, holding in state.positions.items():
        coin = coins.get(mint)
        if coin is not None and holding.token_amount > 0:
            vwap = holding.cost_lamports / holding.token_amount
            if not coin.entered:
                coin.entered = True
                entered_mints.add(mint)
                coin.entry_time = now
                coin.peak_since_entry = vwap
                coin.peak_time = now
            coin.entry_vwap = vwap
    # A coin we entered that no longer holds tokens (and has no buy in
    # flight) is done: never re-enter it.
    for mint in list(entered_mints):
        coin = coins[mint]
        if not coin.exited and mint not in state.positions \
                and not coin.buy_pending and not coin.sell_pending:
            coin.exited = True
            entered_mints.discard(mint)

    orders = []
    cap_orders = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()

    # Exits and scale-outs first.
    for mint in list(state.positions.keys()):
        if len(orders) >= cap_orders:
            break
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or curve.complete or coin.sell_pending:
            continue
        action = exit_action(coin, curve, now)
        if action is None:
            continue
        frac, _final = action
        tokens = state.positions[mint].token_amount
        sell_tokens = tokens if frac >= 1.0 else max(1, int(tokens * frac))
        orders.append({
            "side": "sell", "mint": mint, "token_amount": sell_tokens,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        coin.sell_pending = True
        if frac < 1.0:
            coin.tp_stage += 1
        free -= tx

    # Optional adds (off by default: MAX_ADDS=1).
    if MAX_ADDS > 1:
        for mint in list(state.positions.keys()):
            if len(orders) >= cap_orders:
                break
            coin = coins.get(mint)
            curve = state.curves.get(mint)
            if coin is None or curve is None or curve.complete or coin.exited:
                continue
            if coin.sell_pending or coin.buy_pending or coin.spent >= TARGET_STAKE:
                continue
            if coin.adds >= MAX_ADDS or slot - coin.last_add_slot < ADD_COOLDOWN_SLOTS:
                continue
            price = price_of(curve)
            if coin.entry_vwap > 0:
                gain = price / coin.entry_vwap - 1.0
                if gain < ADD_MIN_GAIN or gain > ADD_MAX_GAIN:
                    continue
            clip = min(state.max_buy_lamports(mint), TARGET_STAKE - coin.spent)
            if clip < MIN_CLIP or free < clip + tx:
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": clip,
                "max_slippage_bps": SLIPPAGE_BPS,
            })
            coin.spent += clip
            coin.adds += 1
            coin.last_add_slot = slot
            coin.buy_pending = True
            free -= clip + tx

    # Add-on: a held low-tier coin crossing the primary threshold earns one
    # extra clip, only while the trade is working and no tranche banked yet.
    if ADD_STAKE > 0:
        seen_add = set()
        for mint in touched:
            if mint in seen_add or len(orders) >= cap_orders:
                continue
            seen_add.add(mint)
            coin = coins.get(mint)
            curve = state.curves.get(mint)
            if coin is None or curve is None or mint not in state.positions:
                continue
            if coin.added_high or coin.exited or coin.sell_pending or coin.buy_pending:
                continue
            if curve.real_quote_reserves < MIN_RQ:
                continue
            coin.added_high = True
            if curve.complete or coin.tp_stage > 0 or coin.exit_now:
                continue
            price = price_of(curve)
            if coin.entry_vwap > 0 and price < coin.entry_vwap * 0.95:
                continue
            clip = min(state.max_buy_lamports(mint), ADD_STAKE)
            if clip < MIN_CLIP or free < clip + tx:
                continue
            orders.append({
                "side": "buy", "mint": mint, "quote_lamports": clip,
                "max_slippage_bps": SLIPPAGE_BPS,
            })
            coin.spent += clip
            coin.adds += 1
            coin.buy_pending = True
            free -= clip + tx

    # Entries: first crossing of each tier, judged once per coin per tier.
    slots_free = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    seen = set()
    for mint in touched:
        if mint in seen:
            continue
        seen.add(mint)
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or coin.entered or coin.exited or coin.buy_pending:
            continue
        rq = curve.real_quote_reserves
        tier = None
        if rq >= MIN_RQ and not coin.decided_high:
            tier = "high"
            coin.decided_high = True
            coin.decided_low = True
        elif rq >= LOW_RQ and not coin.decided_low:
            tier = "low"
            coin.decided_low = True
        if tier is None:
            continue
        if curve.complete or mint in state.positions or rq > MAX_RQ:
            continue
        if coin.created_time and now - coin.created_time > MAX_AGE_SEC:
            continue
        if not flow_ok(coin, now):
            continue
        if slots_free <= 0 or len(orders) >= cap_orders:
            continue
        stake = TARGET_STAKE if tier == "high" else LOW_STAKE
        clip = min(state.max_buy_lamports(mint), stake)
        if clip < MIN_CLIP or free < clip + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": clip,
            "max_slippage_bps": SLIPPAGE_BPS,
        })
        coin.spent += clip
        coin.adds += 1
        coin.last_add_slot = slot
        coin.buy_pending = True
        coin.entry_time = now
        free -= clip + tx
        slots_free -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
